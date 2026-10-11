# syntax=docker/dockerfile:1.7
# Spatial Digital Twin — API + web app + CPU worker image. Build from the repository root:
#   docker build -t sdt-api .
# The same image runs the API (default command) and CPU workers (`python -m app.jobs.worker --resources cpu`).

FROM node:22-bookworm-slim AS web
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim-bookworm AS api
ARG INSTALL_COLMAP=false
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    SDT_ENV=prod \
    SDT_DATA_DIR=/data \
    SDT_FACE_DETECTOR_ONNX=/opt/models/face_detection_yunet_2023mar.onnx \
    SDT_PERSON_DETECTOR_ONNX=/opt/models/object_detection_yolox_2022nov.onnx \
    SDT_DEPTH_ONNX=/opt/models/depth_anything_v2_vits_indoor_dynamic.onnx
RUN apt-get update \
 && apt-get install -y --no-install-recommends fonts-dejavu-core libgomp1 curl \
 && if [ "$INSTALL_COLMAP" = "true" ]; then apt-get install -y --no-install-recommends colmap; fi \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /srv/backend
COPY backend/requirements.txt ./
RUN pip install -r requirements.txt
COPY backend/app ./app
COPY backend/scripts ./scripts
# Works out of the box (~135 MB, sha256-checked): face blurring (privacy, DT-FR-05) with YuNet (MIT), people in
# camera frames and CPU masking with YOLOX-S (Apache-2.0), single-photo depth with Depth Anything V2 Small (Apache-2.0).
RUN python scripts/download_models.py --dir /opt/models
# app/main.py serves ../../frontend/dist relative to itself → /srv/frontend/dist
COPY --from=web /src/frontend/dist /srv/frontend/dist
RUN useradd --system --uid 10001 --home-dir /srv --shell /usr/sbin/nologin sdt \
 && mkdir -p /data && chown sdt /data
USER sdt
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8000/api/v1/health || exit 1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
