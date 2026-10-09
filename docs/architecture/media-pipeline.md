# Media pipeline

Generic Web resolution produces one or more ordered Media Core items. A durable download
job reserves each asset, streams it through bounded safe HTTP, stores it, probes images
or FFmpeg-supported media, then marks it available. PDF documents use a signature check.
The per-asset and per-request-item byte limits are enforced during streaming. The
connection backend dials a validated public IP while retaining the original Host and
HTTPS SNI/certificate name; redirects repeat validation.

```text
DownloadRequest -> download job -> Generic Web -> safe HTTP -> storage
                -> image/PDF/ffprobe inspection -> MediaAsset AVAILABLE
                -> DeliveryReconciler -> Telegram delivery job
```

The Docker image contains FFmpeg and ffprobe. Phase 6 E2E uses a generated local MP4
fixture and asserts persisted ffprobe evidence.

GPU support is opt-in via `compose.gpu.yaml`. Absence of NVIDIA hardware must not make the base application unusable.
