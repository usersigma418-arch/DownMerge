
import json
import os
import subprocess
from threading import Thread
from flask import Flask
import requests
import telebot

# Apna asli Bot Token yahan daalein
BOT_TOKEN = "8454384380:AAG2n-KkSpo4Q7K9olx7tbI5tQHMdcVWL2Y"
bot = telebot.TeleBot(BOT_TOKEN)

# --- Render Port Bind Fix ---
app = Flask(__name__)


@app.route("/")
def home():
  return "Bot is alive!", 200


def run_web_server():
  port = int(os.environ.get("PORT", 10000))
  app.run(host="0.0.0.0", port=port)


# ----------------------------

user_sessions = {}


def normalize_url(raw_text: str):
  """First URL nikalta hai aur agar https:// nahi hai toh add kar deta hai."""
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


@bot.message_handler(commands=["start", "help"])
def send_welcome(message):
  chat_id = message.chat.id
  user_sessions[chat_id] = {"step": "waiting_for_video"}
  bot.reply_to(
      message,
      "👋 **Welcome!**\n\n🎬 **Step 1:** Pehle mujhe **Video URL** bhejo"
      " (`https://` ke saath ya bina bhi chalega).",
      parse_mode="Markdown",
  )


@bot.message_handler(func=lambda message: bool(message.text))
def handle_urls(message):
  chat_id = message.chat.id
  url = normalize_url(message.text)

  if not url:
    return

  if chat_id not in user_sessions:
    bot.reply_to(
        message,
        "⚠️ Pehle `/start` command bhejo taaki process shuru ho sake!",
        parse_mode="Markdown",
    )
    return

  current_step = user_sessions[chat_id].get("step")

  if current_step == "waiting_for_video":
    user_sessions[chat_id]["video_url"] = url
    user_sessions[chat_id]["step"] = "waiting_for_audio"
    bot.reply_to(
        message,
        "✅ **Video URL saved!**\n\n🎧 **Step 2:** Ab wahi matching **Audio URL**"
        " bhejo.",
        parse_mode="Markdown",
    )

  elif current_step == "waiting_for_audio":
    video_url = user_sessions[chat_id]["video_url"]
    audio_url = url
    user_sessions[chat_id] = {}

    msg = bot.reply_to(
        message,
        "📥 **Downloading Video & Audio streams...** Please wait ⏳",
        parse_mode="Markdown",
    )

    vid_file = f"video_{chat_id}.mp4"
    aud_file = f"audio_{chat_id}.mp4"
    out_file = f"final_movie_{chat_id}.mp4"

    try:
      headers = {
          "User-Agent": (
              "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
              " (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
          )
      }

      # 1. Download Video
      r_vid = requests.get(video_url, headers=headers, stream=True, timeout=120)
      r_vid.raise_for_status()
      with open(vid_file, "wb") as f:
        for chunk in r_vid.iter_content(chunk_size=1024 * 1024):
          if chunk:
            f.write(chunk)

      # 2. Download Audio
      bot.edit_message_text(
          "📥 **Downloaded Video.** Downloading Audio stream...",
          chat_id=chat_id,
          message_id=msg.message_id,
          parse_mode="Markdown",
      )
      r_aud = requests.get(audio_url, headers=headers, stream=True, timeout=120)
      r_aud.raise_for_status()
      with open(aud_file, "wb") as f:
        for chunk in r_aud.iter_content(chunk_size=1024 * 1024):
          if chunk:
            f.write(chunk)

      # 3. Merge using FFmpeg
      bot.edit_message_text(
          "⚙️ **Merging Video & Audio together...** (FFmpeg muxing)",
          chat_id=chat_id,
          message_id=msg.message_id,
          parse_mode="Markdown",
      )

      command = [
          "ffmpeg",
          "-i",
          vid_file,
          "-i",
          aud_file,
          "-c",
          "copy",
          out_file,
          "-y",
      ]
      subprocess.run(command, check=True)

      file_size_mb = os.path.getsize(out_file) / (1024 * 1024)

      # 4. Safe Splitting Check (~40MB target so bitrate spikes never cross 50MB)
      if file_size_mb > 48:
        bot.edit_message_text(
            f"📦 File size is `{round(file_size_mb, 2)} MB`. Splitting into"
            " safe parts...",
            chat_id=chat_id,
            message_id=msg.message_id,
            parse_mode="Markdown",
        )

        probe_cmd = [
            "ffprobe",
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            out_file,
        ]
        probe_res = subprocess.run(
            probe_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        probe_data = json.loads(probe_res.stdout)
        total_duration = float(probe_data["format"]["duration"])

        target_part_size_mb = 40.0
        num_parts = int(file_size_mb // target_part_size_mb) + 1
        segment_duration = total_duration / num_parts

        output_pattern = f"part_{chat_id}_%03d.mp4"
        subprocess.run([
            "ffmpeg",
            "-i",
            out_file,
            "-c",
            "copy",
            "-f",
            "segment",
            "-segment_time",
            str(segment_duration),
            "-reset_timestamps",
            "1",
            output_pattern,
        ])

        parts = sorted(
            [p for p in os.listdir(".") if p.startswith(f"part_{chat_id}_")]
        )
        bot.delete_message(chat_id, msg.message_id)

        for i, part in enumerate(parts):
          part_size = round(os.path.getsize(part) / (1024 * 1024), 1)
          bot.send_message(
              chat_id,
              f"📤 Sending Part **{i+1}** of **{len(parts)}** (~{part_size}MB)"
              " 🚀",
              parse_mode="Markdown",
          )
          with open(part, "rb") as pf:
            bot.send_video(
                chat_id,
                pf,
                caption=f"Part {i+1}/{len(parts)} (~{part_size}MB) 🎬",
            )
          os.remove(part)

      else:
        bot.edit_message_text(
            "📤 **Uploading merged video to Telegram...** 🚀",
            chat_id=chat_id,
            message_id=msg.message_id,
            parse_mode="Markdown",
        )
        with open(out_file, "rb") as video_to_send:
          bot.send_video(
              chat_id,
              video_to_send,
              caption="✅ **Merged & Sent Successfully!** 🎬",
              parse_mode="Markdown",
          )
        bot.delete_message(chat_id, msg.message_id)

    except Exception as e:
      bot.edit_message_text(
          f"⚠️ **Error during processing:** `{str(e)}`",
          chat_id=chat_id,
          message_id=msg.message_id,
          parse_mode="Markdown",
      )

    for f in [vid_file, aud_file, out_file]:
      if os.path.exists(f):
        os.remove(f)


if __name__ == "__main__":
  Thread(target=run_web_server, daemon=True).start()
  print("Clearing webhooks and starting bot...")
  bot.remove_webhook()
  bot.infinity_polling(none_stop=True)
  
