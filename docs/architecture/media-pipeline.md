# Media pipeline

Media processing is centralized and will be implemented after the durable job engine.

```text
download -> ffprobe -> compatibility plan
                    ├─ passthrough
                    ├─ remux
                    └─ transcode -> NVENC when available, CPU fallback otherwise
```

The Docker image already contains FFmpeg and ffprobe so the infrastructure is ready before source adapters are implemented.

GPU support is opt-in via `compose.gpu.yaml`. Absence of NVIDIA hardware must not make the base application unusable.
