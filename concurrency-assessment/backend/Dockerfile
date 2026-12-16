FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_DB_PATH=/data/app.db \
    APP_LEGACY_DB_PATH=/data/legacy.db \
    APP_KEY_ENV_PATH=/data/key.env \
    APP_LOG_JSON=true \
    WEB_CONCURRENCY=2

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app

EXPOSE 8000
# Several worker processes per container; several containers behind Nginx.
# All of them share /data (a local Docker volume) - see docs/MULTI_WORKER.md.
CMD ["sh", "-c", "gunicorn app.main:app -k uvicorn.workers.UvicornWorker -w ${WEB_CONCURRENCY} -b 0.0.0.0:8000 --graceful-timeout 30 --timeout 120"]
