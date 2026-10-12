FROM node:24.19.0-bookworm-slim AS node-runtime

FROM ubuntu:24.04

COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       ca-certificates \
       curl \
       ffmpeg \
       python3 \
       python3-pip \
       python3-venv \
       tini \
    && rm -rf /var/lib/apt/lists/*

RUN python3 -m venv /opt/venv \
    && pip install --upgrade pip setuptools wheel

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
COPY alembic.ini ./
COPY migrations ./migrations

RUN --mount=type=cache,target=/root/.cache/pip \
    (pip install --retries 5 . || pip install --retries 5 . || pip install --retries 5 .) \
    && node --version \
    && ffmpeg -hide_banner -version \
    && ffprobe -hide_banner -version \
    && (ffmpeg -hide_banner -encoders 2>/dev/null | grep -q 'h264_nvenc' \
        && echo 'FFmpeg: h264_nvenc is compiled in' \
        || echo 'FFmpeg: h264_nvenc is not compiled in; CPU fallback will be used')

RUN useradd --create-home --uid 10001 mybots \
    && mkdir -p /data/media /data/tmp \
    && chown -R mybots:mybots /app /data

USER mybots

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "mybots"]
