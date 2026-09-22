# ADR 0004 — Docker-first FFmpeg with optional NVIDIA GPU

**Status:** Accepted

FFmpeg and ffprobe are OS dependencies baked into the app image. GPU access is enabled with the Compose GPU override and is treated as a runtime capability.

The application will prefer NVENC when configured/available and will retain a CPU `libx264` fallback. Capability detection must verify both encoder presence and an actual encode self-test before production code relies on NVENC.
