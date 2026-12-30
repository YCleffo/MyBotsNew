"""ffprobe JSON adapter; no shell execution and bounded output."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

# Only local, single-file containers. Exclude playlist, concat and manifest demuxers.
LOCAL_FORMATS = (
    "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,flv,mpegts,mpeg,ogg,asf,"
    "mp3,aac,wav,flac,ape,amr,ac3,aiff,opus,mjpeg,png_pipe,jpeg_pipe,webp_pipe,gif,bmp_pipe,avif"
)


class MediaProbeError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class MediaInspectionResult:
    """Single normalized inspection payload persisted on an asset."""

    mime_type: str | None = None
    container: str | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    pixel_format: str | None = None
    width: int | None = None
    height: int | None = None
    duration_ms: int | None = None
    bitrate_bps: int | None = None
    raw_probe: dict[str, Any] | None = None


def normalize_ffprobe(raw: dict[str, Any], mime_type: str | None = None) -> MediaInspectionResult:
    streams_value = raw.get("streams")
    format_value = raw.get("format")
    if not isinstance(streams_value, list) or not isinstance(format_value, dict):
        raise MediaProbeError("ffprobe result lacks streams or format")
    stream_values = cast(list[object], streams_value)
    streams = [cast(dict[str, Any], stream) for stream in stream_values if isinstance(stream, dict)]
    format_info = cast(dict[str, Any], format_value)
    empty_stream: dict[str, Any] = {}
    video = next(
        (stream for stream in streams if stream.get("codec_type") == "video"), empty_stream
    )
    audio = next(
        (stream for stream in streams if stream.get("codec_type") == "audio"), empty_stream
    )
    try:
        duration = format_info.get("duration")
        duration_ms = int(float(duration) * 1000) if duration is not None else None
        bitrate = format_info.get("bit_rate")
        bitrate_bps = int(bitrate) if bitrate is not None else None
        width = int(video["width"]) if video.get("width") is not None else None
        height = int(video["height"]) if video.get("height") is not None else None
    except (TypeError, ValueError) as exc:
        raise MediaProbeError("ffprobe result contains invalid numeric metadata") from exc
    return MediaInspectionResult(
        mime_type=mime_type,
        container=str(format_info.get("format_name", "")).split(",", 1)[0] or None,
        video_codec=video.get("codec_name") if isinstance(video.get("codec_name"), str) else None,
        audio_codec=audio.get("codec_name") if isinstance(audio.get("codec_name"), str) else None,
        pixel_format=video.get("pix_fmt") if isinstance(video.get("pix_fmt"), str) else None,
        width=width,
        height=height,
        duration_ms=duration_ms,
        bitrate_bps=bitrate_bps,
        raw_probe=raw,
    )


class MediaProbe:
    def __init__(self, ffprobe_bin: str = "ffprobe", timeout_seconds: float = 60.0) -> None:
        self.ffprobe_bin = ffprobe_bin
        self.timeout_seconds = timeout_seconds

    async def probe(self, path: Path, *, local_media: bool = False) -> dict[str, Any]:
        process = await asyncio.create_subprocess_exec(
            self.ffprobe_bin,
            "-v",
            "error",
            *(
                ["-protocol_whitelist", "file", "-format_whitelist", LOCAL_FORMATS]
                if local_media
                else []
            ),
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), self.timeout_seconds)
        except asyncio.CancelledError:
            process.kill()
            await process.wait()
            raise
        except TimeoutError as exc:
            process.kill()
            await process.wait()
            raise MediaProbeError("ffprobe timed out") from exc
        if process.returncode != 0:
            raise MediaProbeError(stderr[-4096:].decode(errors="replace"))
        try:
            return json.loads(stdout[: 1024 * 1024])
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise MediaProbeError("ffprobe returned invalid JSON") from exc
