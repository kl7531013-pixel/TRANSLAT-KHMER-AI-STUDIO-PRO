FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fontconfig fonts-noto-core fonts-noto-extra fonts-khmeros tesseract-ocr tesseract-ocr-khm tesseract-ocr-eng && fc-cache -f && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN mkdir -p uploads outputs models
EXPOSE 10000
CMD ["sh","-c","uvicorn bootstrap:app --host 0.0.0.0 --port ${PORT:-10000}"]
