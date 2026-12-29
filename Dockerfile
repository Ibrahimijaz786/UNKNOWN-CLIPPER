# syntax=docker/dockerfile:1
# Unknown Clipper app image. The bot target below adds only the Discord dependencies.
FROM python:3.11-slim AS app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    UNKNOWN_CLIPPER_HOST=0.0.0.0 \
    UNKNOWN_CLIPPER_PORT=8765 \
    UNKNOWN_CLIPPER_DATA=/data \
    UNKNOWN_CLIPPER_MODELS=/data/models \
    UNKNOWN_CLIPPER_STORAGE_FILE=/data/storage.json \
    UNKNOWN_CLIPPER_AUTO_INSTALL_TOOLS=0

WORKDIR /app

# ffmpeg/ffprobe are required for media work. Deno lets yt-dlp run the
# JavaScript used for YouTube PO tokens. Noto fonts cover emoji and fallback scripts.
# git, curl and gnupg keep the existing manual update/tool-install paths usable.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bzip2 ca-certificates curl ffmpeg fonts-noto-core fonts-noto-cjk fonts-noto-color-emoji git gnupg \
    && rm -rf /var/lib/apt/lists/*
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY studio ./studio
COPY web ./web
COPY bot ./bot
COPY install-tools.sh VERSION ./
RUN mkdir -p /data/downloads

EXPOSE 8765
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=3).close()"]
CMD ["python", "-m", "studio.server"]

# Optional Discord bot image: docker compose --profile bot up -d
FROM app AS bot
RUN python -m pip install --no-cache-dir -r bot/requirements.txt
HEALTHCHECK NONE
CMD ["python", "bot/bot.py"]
