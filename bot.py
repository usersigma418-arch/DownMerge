import json
import os
import subprocess
from threading import Thread
from flask import Flask
import requests
import telebot

# ================== CONFIG ==================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")

# Agar Local Bot API server live hai toh True rakho -> poori video ek saath bhejega
# Agar normal Telegram API (50MB limit) par chalana hai toh False rakho
USE_LOCAL_API = False
LOCAL_API_URL = os.environ.get(
    "LOCAL_API_URL", "http://localhost:8081/bot{0}/{1}"
)

# Standard API ke liye strict max part size (MB) - 50MB hard limit se safe niche
MAX_SAFE_PART_MB = 45.0
SPLIT_TRIGGER_MB = 48.0
# ============================================

if USE_LOCAL_API:
  telebot.apihelper.API_URL = LOCAL_API_URL

bot = telebot.TeleBot(BOT_TOKEN)
user_sessions = {}

# Render / Web health check server
app = Flask(__name__)


@app.route("/")
def health():
  return "OK", 200


def run_web():
  port = int(os.environ.get("PORT", 10000))
  app.run(host="0.0.0.0", port=port)


def safe_edit(chat_id, message_id, text):
  try:
    bot.edit_message_text(
        text, chat_id=chat_id, message_id=message_id, parse_mode="Markdown"
    )
  except Exception:
    pass


def safe_delete(chat_id, message_id):
  try:
    bot.delete_message(chat_id, message_id)
  except Exception:
    pass


def normalize_url(raw_text: str):
  if not raw_text:
    return None
  for line in raw_text.splitlines():
    token = line.strip().split()[0] if line.strip() else ""
    if not token:
      continue
    if token.startswith("http://") or token.startswith("https://"):
      return token
    if "." in token and ("/" in token or "amazon" in token or "mp4" in token):
      return "https://" + token
  return None


def get_media_duration(file_path: str) -> float:
  probe_cmd = [
      "ffprobe",
      "-v",
      "quiet",
      "-print_format",
      "json",
      "-show_format",
      file_path,
  ]
  res = subprocess.run(
      probe_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
  )
  data = json.loads(res.stdout)
  return float(data["format"]["duration"])


def split_file_strictly(input_path: str, prefix: str, target_mb: float):
  """File ko target_mb ke hisab se kaat-ta hai aur agar koi part >= 48MB nikle toh use aur todta hai."""
  size_mb = os.path.getsize(input_path) / (1024 * 1024)
  duration = get_media_duration(input_path)

  num_parts = max(2, int(size_mb // target_mb) + 1)
  seg_duration = max(1.0, duration / num_parts)

  pattern = f"{prefix}_%03d.mp4"
  subprocess.run(
      [
          "ffmpeg",
          "-hide_banner",
          "-loglevel",
          "error",
          "-i",
          input_path,
          "-c",
          "copy",
          "-f",
          "segment",
          "-segment_time",
          str(seg_duration),
          "-reset_timestamps",
          "1",
          "-y",
          pattern,
      ],
      check=True,
  )

  raw_parts = sorted(
      [f for f in os.listdir(".") if f.startswith(f"{prefix}_") and f.endswith(".mp4")]
  )
  final_parts = []

  for idx, p in enumerate(raw_parts):
    p_mb = os.path.getsize(p) / (1024 * 1024)
    if p_mb > SPLIT_TRIGGER_MB:
      # Agar yeh part bhi bada nikal gaya toh isko do hisso mein aur kaat do
      sub_prefix = f"{prefix}_sub{idx}"
      sub_parts = split_file_strictly(p, sub_prefix, target_mb * 0.75)
      final_parts.extend(sub_parts)
      if os.path.exists(p):
        os.remove(p)
    else:
      final_parts.append(p)

  return sorted(final_parts)


@bot.message_handler(commands=["start", "help"])
def send_welcome(message):
  chat_id = message.chat.id
  user_sessions[chat_id] = {"step": "waiting_for_video"}
  mode_text = (
      "Local API (Full Video)"
      if USE_LOCAL_API
      else f"Standard API (<{SPLIT_TRIGGER_MB}MB Parts)"
  )
  bot.reply_to(
      message,
      f"👋 *Welcome!* (Mode: `{mode_text}`)\n\n🎬 *Step 1:* Pehle *Video URL*"
      " bhejo.",
      parse_mode="Markdown",
  )


@bot.message_handler(func=lambda message: bool(message.text))
def handle_urls(message):
  chat_id = message.chat.id
  url = normalize_url(message.text)
  if not url:
    return

  if chat_id not in user_sessions or not user_sessions[chat_id].get("step"):
    bot.reply_to(message, "⚠️ Pehle `/start` bhejo.", parse_mode="Markdown")
    return

  step = user_sessions[chat_id]["step"]

  if step == "waiting_for_video":
    user_sessions[chat_id]["video_url"] = url
    user_sessions[chat_id]["step"] = "waiting_for_audio"
    bot.reply_to(
        message,
        "✅ *Video URL saved!*\n\n🎧 *Step 2:* Ab matching *Audio URL* bhejo.",
        parse_mode="Markdown",
    )
    return

  if step == "waiting_for_audio":
    video_url = user_sessions[chat_id]["video_url"]
    audio_url = url
    user_sessions[chat_id] = {}

    status_msg = bot.reply_to(
        message, "📥 *Downloading streams...*", parse_mode="Markdown"
    )
    vid_file = f"video_{chat_id}.mp4"
    aud_file = f"audio_{chat_id}.mp4"
    out_file = f"merged_{chat_id}.mp4"
    parts_to_cleanup = []

    try:
      headers = {
          "User-Agent": (
              "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
              " (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
          )
      }

      r_vid = requests.get(video_url, headers=headers, stream=True, timeout=180)
      r_vid.raise_for_status()
      with open(vid_file, "wb") as f:
        for chunk in r_vid.iter_content(chunk_size=2 * 1024 * 1024):
          if chunk:
            f.write(chunk)

      safe_edit(
          chat_id,
          status_msg.message_id,
          "🎧 *Downloading audio stream...*",
      )
      r_aud = requests.get(audio_url, headers=headers, stream=True, timeout=180)
      r_aud.raise_for_status()
      with open(aud_file, "wb") as f:
        for chunk in r_aud.iter_content(chunk_size=2 * 1024 * 1024):
          if chunk:
            f.write(chunk)

      safe_edit(
          chat_id,
          status_msg.message_id,
          "⚙️ *Merging video & audio (stream copy)...*",
      )
      subprocess.run(
          [
              "ffmpeg",
              "-hide_banner",
              "-loglevel",
              "error",
              "-i",
              vid_file,
              "-i",
              aud_file,
              "-c",
              "copy",
              "-movflags",
              "+faststart",
              "-y",
              out_file,
          ],
          check=True,
      )

      total_mb = os.path.getsize(out_file) / (1024 * 1024)

      # Agar Local API active hai toh poori file ek saath bhej do
      if USE_LOCAL_API or total_mb <= SPLIT_TRIGGER_MB:
        safe_edit(
            chat_id,
            status_msg.message_id,
            f"📤 *Uploading ({round(total_mb, 1)} MB)...*",
        )
        with open(out_file, "rb") as vf:
          bot.send_video(
              chat_id,
              vf,
              caption=f"✅ *Merged ({round(total_mb, 1)} MB)*",
              parse_mode="Markdown",
          )
        safe_delete(chat_id, status_msg.message_id)
      else:
        safe_edit(
            chat_id,
            status_msg.message_id,
            f"✂️ *File {round(total_mb, 1)} MB hai — strict <{MAX_SAFE_PART_MB}MB"
            " parts bana raha hoon...*",
        )
        parts = split_file_strictly(
            out_file, f"part_{chat_id}", MAX_SAFE_PART_MB
        )
        parts_to_cleanup = parts
        safe_delete(chat_id, status_msg.message_id)

        total_parts = len(parts)
        for i, part_path in enumerate(parts, start=1):
          if not os.path.exists(part_path):
            continue
          p_size = round(os.path.getsize(part_path) / (1024 * 1024), 1)
          with open(part_path, "rb") as pf:
            bot.send_video(
                chat_id,
                pf,
                caption=f"Part {i}/{total_parts} ({p_size} MB)",
            )
          os.remove(part_path)

    except Exception as e:
      safe_edit(
          chat_id, status_msg.message_id, f"❌ *Error:* `{str(e)}`"
      )

    finally:
      for f_path in [vid_file, aud_file, out_file] + parts_to_cleanup:
        if f_path and os.path.exists(f_path):
          try:
            os.remove(f_path)
          except Exception:
            pass


if __name__ == "__main__":
  Thread(target=run_web, daemon=True).start()
  print("Starting DownMerge bot...")
  bot.remove_webhook()
  bot.infinity_polling(none_stop=True, timeout=60, long_polling_timeout=60)
  
