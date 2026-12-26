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

# Use /tmp for writable storage on Hugging Face Spaces
ENV HOME=/tmp/home \
    CARGODOC_DB=/tmp/cargodoc.db \
    CARGODOC_REVIEW_DB=/tmp/cargodoc_reviews.db \
    CARGODOC_API_URL=http://127.0.0.1:8000 \
    PYTHONUNBUFFERED=1

RUN useradd --no-create-home appuser \
    && mkdir -p /tmp/home \
    && chown -R appuser /tmp/home
USER appuser

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD \
    python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/api/health'); u.urlopen('http://127.0.0')"

# Run FastAPI on 8000 and Streamlit on Hugging Face's required port 7860
CMD ["bash", "-c", "uvicorn backend.main:app --host 127.0.0.1 --port 8000 & streamlit run frontend/app.py --server.address 0.0.0.0 --server.port 7860 --server.headless true --server.maxUploadSize 10 --browser.gatherUsageStats false & wait -n; exit 1"]
