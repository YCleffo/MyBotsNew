FROM public.ecr.aws/ubuntu/ubuntu:24.04@sha256:5ce7043d3beb84e91bfeecacb5fafc80602bf247a1dd6016bc0fe7d69d707eca

ARG NODE_VERSION=24.21.0
ARG TARGETARCH

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH

RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    ffmpeg \
    python3 \
    python3-venv \
    xz-utils \
    tini \
    && case "$TARGETARCH" in \
    amd64) node_arch=x64 ;; \
    arm64) node_arch=arm64 ;; \
    arm) node_arch=armv7l ;; \
    *) echo "Unsupported Node.js target architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac \
    && node_archive="node-v${NODE_VERSION}-linux-${node_arch}.tar.xz" \
    && curl --fail --silent --show-error --location \
    "https://nodejs.org/dist/v${NODE_VERSION}/${node_archive}" --output "/tmp/${node_archive}" \
    && curl --fail --silent --show-error --location \
    "https://nodejs.org/dist/v${NODE_VERSION}/SHASUMS256.txt" --output /tmp/SHASUMS256.txt \
    && (cd /tmp && grep " ${node_archive}$" SHASUMS256.txt | sha256sum --check --status) \
    && tar --extract --xz --to-stdout --file "/tmp/${node_archive}" \
    "node-v${NODE_VERSION}-linux-${node_arch}/bin/node" > /usr/local/bin/node \
    && chmod 0755 /usr/local/bin/node \
    && rm -f "/tmp/${node_archive}" /tmp/SHASUMS256.txt \
    && apt-get purge -y --auto-remove xz-utils \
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
