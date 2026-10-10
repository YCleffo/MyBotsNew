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

## YouTube source path

```text
DownloadRequest -> YouTubeAdapter -> YtDlpRunner metadata -> FetchSpec
                -> existing download job -> yt_dlp or safe_http backend
                -> existing StorageService -> image/ffprobe inspection
                -> MediaAsset AVAILABLE -> DeliveryReconciler -> Telegram delivery
```

`FetchSpec.max_bytes` and `ResolvedContent.max_total_bytes` carry source-specific
limits into the common handler. Video and audio are acquired by yt-dlp into an
isolated bounded directory and then streamed into existing storage. Thumbnails
use the same yt-dlp acquisition backend. Metadata-only requests create the
media graph without binary assets.

For media identity, the repository checks the request origin first, then the
canonical `(source_id, external_id)` item, then inserts. Different requests keep
their own origins while reusing an available asset with the same variant key.
Collections persist the adapter's semantic kind, including `playlist`.

The installed yt-dlp is replaceable source infrastructure. It is not a second
queue, storage system, or delivery architecture.
