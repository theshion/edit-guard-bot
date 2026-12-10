FROM python:3.12-slim
# ffmpeg pulls frames out of videos, GIFs and video stickers for scanning
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Download the screening models once, at build time (kept in the image)
COPY vision.py fetch_models.py ./
RUN python fetch_models.py
COPY bot.py automod.py ai_mod.py ./
ENV DB_PATH=/data/bot.db
VOLUME /data
CMD ["python", "bot.py"]
