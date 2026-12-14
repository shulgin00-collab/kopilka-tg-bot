FROM python:3.12-slim

ARG INSTALL_EXTRAS=true

ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    STORAGE_DIR=/data \
    WEB_HOST=0.0.0.0 \
    WEB_PORT=8088

WORKDIR /app

RUN if [ "$INSTALL_EXTRAS" = "true" ]; then \
        apt-get update && apt-get install -y --no-install-recommends \
            ffmpeg \
            tesseract-ocr \
            tesseract-ocr-rus \
            tesseract-ocr-eng \
            ca-certificates \
        && rm -rf /var/lib/apt/lists/*; \
    fi

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && if [ "$INSTALL_EXTRAS" = "true" ]; then pip install --no-cache-dir yt-dlp pypdf; fi

COPY *.py .

VOLUME /data
EXPOSE 8088

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, socket; p=int(os.getenv('WEB_PORT') or os.getenv('PORT') or 8088); p and socket.create_connection(('127.0.0.1', p), 3).close()" || exit 1

CMD ["python", "-u", "bot.py"]
