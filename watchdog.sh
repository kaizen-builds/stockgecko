#!/bin/bash
# Restarts the bot if Telegram updates sit unhandled (stuck poll) or the process dies.
cd "$(dirname "$0")"
strikes=0
while true; do
  T=$(grep '^TELEGRAM_BOT_TOKEN=' .env | cut -d= -f2-)
  n=$(curl -s --max-time 10 "https://api.telegram.org/bot$T/getWebhookInfo" | grep -o '"pending_update_count":[0-9]*' | cut -d: -f2)
  if ! pgrep -f '.venv/bin/python bot.py' >/dev/null; then strikes=99; elif [ "${n:-0}" -gt 0 ]; then strikes=$((strikes+1)); else strikes=0; fi
  if [ $strikes -ge 2 ]; then
    pkill -f '.venv/bin/python bot.py'; sleep 2
    echo "--- watchdog restart $(date) ---" >> bot.log
    nohup .venv/bin/python bot.py >> bot.log 2>&1 &
    strikes=0
  fi
  sleep 30
done
