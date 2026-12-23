FROM aiogram/telegram-bot-api:latest
USER root
RUN apk add --no-cache python3 py3-pip curl bash ffmpeg
WORKDIR /app
COPY requirements.txt .
RUN pip3 install --no-cache-dir --break-system-packages -r requirements.txt
COPY bot.py start.sh profile.jpg ./
RUN chmod +x start.sh
CMD ["bash", "start.sh"]
