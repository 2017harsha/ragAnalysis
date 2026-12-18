# Single-service image (Render and similar hosts): builds the frontend, then the
# backend serves both the app and /api from one origin, on the port in $PORT.
# For your own server, use docker-compose.yml (Caddy proxy + backend) instead.

FROM node:22-alpine AS web
WORKDIR /web
COPY frontEnd/package.json frontEnd/package-lock.json ./
RUN npm ci
COPY frontEnd/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    STATIC_DIR=/app/static \
    PORT=8000

WORKDIR /app
COPY backEnd/requirements.txt .
RUN pip install -r requirements.txt
COPY backEnd/app ./app
COPY --from=web /web/dist ./static

RUN useradd --system --uid 10001 --no-create-home appuser
USER appuser

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import os,urllib.request,sys; sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/health', timeout=4).status == 200 else 1)"

# One worker on purpose: sessions live in this process's memory.
# The host's load balancer is the only client, so forwarded headers are trusted.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --workers 1 --proxy-headers --forwarded-allow-ips '*'"]
