# Dockerfile — Smart Parking Cloud AI (FastAPI + MobileNetV3-Small + Dashboard)
# Dirancang untuk Hugging Face Spaces (Docker SDK, port default 7860, 16 GB RAM gratis)
# dan kompatibel dengan platform container lain melalui env PORT.

FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=7860

RUN apt-get update && apt-get install -y --no-install-recommends \
    libglib2.0-0 \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# Non-root user (UID 1000 sesuai standar Hugging Face Spaces)
RUN useradd -m -u 1000 user
WORKDIR /app

# Pasang PyTorch CPU wheel terlebih dahulu agar ukuran image tetap ringan
RUN pip install --upgrade pip && \
    pip install --extra-index-url https://download.pytorch.org/whl/cpu \
        torch==2.5.1+cpu torchvision==0.20.1+cpu

COPY requirements-deploy.txt .
RUN pip install -r requirements-deploy.txt

COPY config.json ./
COPY src/ ./src/
COPY web/ ./web/
COPY data/ ./data/
COPY experiments/task3_mobilenetv3_small_public/best.pt ./experiments/task3_mobilenetv3_small_public/best.pt

RUN mkdir -p /app/data/reports && chown -R user:user /app
USER user

EXPOSE 7860

CMD ["sh", "-c", "uvicorn api_server:app --app-dir src --host 0.0.0.0 --port ${PORT:-7860}"]
