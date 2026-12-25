# One image holding the FastAPI backend and the Streamlit dashboard.
FROM python:3.11-slim

# libgomp1: PaddlePaddle. The others: OpenCV, which PaddleOCR imports.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       libgomp1 libgl1 libglib2.0-0 libsm6 libxext6 libxrender1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir "streamlit[pdf]" requests pandas httpx

COPY backend/ backend/
COPY frontend/ frontend/

# HOME is on the volume so downloaded OCR models survive container restarts.
ENV HOME=/data/home \
    CARGODOC_DB=/data/cargodoc.db \
    CARGODOC_REVIEW_DB=/data/cargodoc_reviews.db \
    CARGODOC_API_URL=http://127.0.0.1:8000 \
    PYTHONUNBUFFERED=1
RUN useradd --no-create-home appuser \
    && mkdir -p /data/home \
    && chown -R appuser /data
USER appuser
VOLUME /data
EXPOSE 8000 8501

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD \
    python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/api/health'); u.urlopen('http://127.0.0.1:8501/_stcore/health')"

# If either process exits, the container exits, so a restart policy can act.
CMD ["bash", "-c", "uvicorn backend.main:app --host 0.0.0.0 --port 8000 & streamlit run frontend/app.py --server.address 0.0.0.0 --server.port 8501 --server.headless true --server.maxUploadSize 10 --browser.gatherUsageStats false & wait -n; exit 1"]
