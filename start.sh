#!/bin/bash
set -e
if [ -n "$TELEGRAM_API_ID" ] && [ -n "$TELEGRAM_API_HASH" ]; then
  mkdir -p /var/lib/telegram-bot-api /tmp/telegram-bot-api
  telegram-bot-api --api-id="$TELEGRAM_API_ID" --api-hash="$TELEGRAM_API_HASH" \
    --local --http-port=8081 --dir=/var/lib/telegram-bot-api \
    --temp-dir=/tmp/telegram-bot-api &
  for i in $(seq 1 30); do
    if curl -s "http://127.0.0.1:8081/bot$BOT_TOKEN/getMe" | grep -q '"ok":true'; then
      echo "[local-api] ready"
      break
    fi
    if [ "$i" = "5" ]; then
      echo "[local-api] logging bot out of cloud API once"
      curl -s "https://api.telegram.org/bot$BOT_TOKEN/logOut" || true
    fi
    sleep 2
  done
  export BOT_API_ROOT="http://127.0.0.1:8081"
fi
exec python3 -u bot.py
