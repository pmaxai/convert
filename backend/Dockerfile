# Built from the repository root; see docker-compose.yml.
FROM node:22-alpine AS interface
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run check && npm run build

FROM python:3.13-slim-trixie AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONPATH=/app
WORKDIR /app
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
 && install -d -o app -g app /data
COPY backend/constraints.txt ./

FROM base AS web
COPY backend/requirements-web.txt ./
RUN pip install -r requirements-web.txt -c constraints.txt
COPY backend/plainconvert ./plainconvert
COPY --from=interface /src/dist ./static
USER app
EXPOSE 8000
CMD ["uvicorn", "plainconvert.web:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-server-header", "--proxy-headers", "--timeout-graceful-shutdown", "10"]

FROM base AS worker
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ffmpeg librsvg2-bin pandoc poppler-utils \
      libreoffice-writer-nogui libreoffice-impress-nogui libreoffice-draw-nogui \
      tesseract-ocr tesseract-ocr-eng tesseract-ocr-deu \
      libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fontconfig \
      fonts-liberation fonts-dejavu-core fonts-crosextra-carlito fonts-crosextra-caladea \
      fonts-noto-core fonts-noto-cjk fonts-noto-color-emoji \
 && rm -rf /var/lib/apt/lists/* \
 && fc-cache -f
COPY backend/requirements-worker.txt ./
RUN pip install -r requirements-worker.txt -c constraints.txt
COPY backend/plainconvert ./plainconvert
USER app
CMD ["python", "-m", "plainconvert.worker"]

# Runs the whole test suite with the very tools that will be used in production.
FROM worker AS test
USER root
RUN apt-get update && apt-get install -y --no-install-recommends redis-server procps && rm -rf /var/lib/apt/lists/*
COPY backend/requirements-web.txt ./
RUN pip install -r requirements-web.txt pytest httpx -c constraints.txt
COPY backend/pyproject.toml ./
COPY backend/tests ./tests
USER app
ENV HOME=/tmp
CMD ["sh", "-c", "redis-server --save '' --appendonly no --daemonize yes --dir /tmp >/dev/null && pytest -q --tb=short -p no:cacheprovider"]
