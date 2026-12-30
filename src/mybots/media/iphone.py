"""Convert downloaded media into iPhone-compatible formats with FFmpeg."""

from __future__ import annotations

import asyncio
from pathlib import Path

from mybots.core.errors import PermanentJobError
from mybots.media.ffmpeg import FfmpegError, FfmpegRunner
from mybots.media.probe import MediaInspectionResult
from mybots.storage.service import StorageService

_COMPATIBLE_VIDEO_CODECS = {"h264"}
_COMPATIBLE_AUDIO_CODECS = {"aac"}
_COMPATIBLE_CONTAINERS = {"mp4", "mov"}


def _is_apple_video_ready(inspection: MediaInspectionResult) -> bool:
    return (
        inspection.video_codec in _COMPATIBLE_VIDEO_CODECS
        and inspection.pixel_format in {None, "yuv420p"}
        and inspection.audio_codec in _COMPATIBLE_AUDIO_CODECS | {None}
        and inspection.container in _COMPATIBLE_CONTAINERS
    )


def _is_apple_audio_ready(inspection: MediaInspectionResult) -> bool:
    if inspection.audio_codec == "mp3" and inspection.container == "mp3":
        return True
    return (
        inspection.audio_codec in _COMPATIBLE_AUDIO_CODECS
        and inspection.container in _COMPATIBLE_CONTAINERS
    )


async def prepare_apple_media(
    source: Path,
    kind: str,
    inspection: MediaInspectionResult,
    *,
    ffmpeg: FfmpegRunner,
    storage: StorageService,
    max_bytes: int | None,
) -> Path | None:
    """Return a converted temp path when the source is not iPhone-friendly."""
    if kind == "video":
        if inspection.video_codec is None:
            return None
        if _is_apple_video_ready(inspection):
            return await _remux_faststart(source, ffmpeg, storage, max_bytes)
        return await _transcode_video(source, ffmpeg, storage, max_bytes)
    if kind == "audio":
        if inspection.audio_codec is None:
            return None
        if _is_apple_audio_ready(inspection):
            return None
        return await _transcode_audio(source, ffmpeg, storage, max_bytes)
    return None


async def _remux_faststart(
    source: Path,
    ffmpeg: FfmpegRunner,
    storage: StorageService,
    max_bytes: int | None,
) -> Path | None:
    output = storage.temporary_path(".mp4")
    try:
        await ffmpeg.run(
            [
                "-y",
                "-i",
                str(source),
                "-map",
                "0:v:0",
                "-map",
                "0:a?",
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                str(output),
            ],
            output=output,
        )
    except FfmpegError:
        await _unlink(output)
        return None
    await _enforce_limit(output, max_bytes)
    return output


async def _transcode_video(
    source: Path,
    ffmpeg: FfmpegRunner,
    storage: StorageService,
    max_bytes: int | None,
) -> Path:
    output = storage.temporary_path(".mp4")
    audio_args = ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
    nvenc_args = [
        "-c:v",
        "h264_nvenc",
        "-preset",
        "p5",
        "-cq",
        "19",
        "-pix_fmt",
        "yuv420p",
    ]
    libx264_args = [
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
    ]
    try:
        try:
            await ffmpeg.run(
                [
                    "-y",
                    "-i",
                    str(source),
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a?",
                    *nvenc_args,
                    *audio_args,
                    "-movflags",
                    "+faststart",
                    str(output),
                ],
                output=output,
            )
        except FfmpegError:
            await _unlink(output)
            await ffmpeg.run(
                [
                    "-y",
                    "-i",
                    str(source),
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a?",
                    *libx264_args,
                    *audio_args,
                    "-movflags",
                    "+faststart",
                    str(output),
                ],
                output=output,
            )
    except FfmpegError as exc:
        await _unlink(output)
        raise PermanentJobError(
            "Не удалось преобразовать видео в формат для iPhone.", "media_transcode_failed"
        ) from exc
    await _enforce_limit(output, max_bytes)
    return output


async def _transcode_audio(
    source: Path,
    ffmpeg: FfmpegRunner,
    storage: StorageService,
    max_bytes: int | None,
) -> Path:
    output = storage.temporary_path(".mp3")
    try:
        await ffmpeg.run(
            [
                "-y",
                "-i",
                str(source),
                "-vn",
                "-codec:a",
                "libmp3lame",
                "-b:a",
                "320k",
                str(output),
            ],
            output=output,
        )
    except FfmpegError as exc:
        await _unlink(output)
        raise PermanentJobError(
            "Не удалось преобразовать аудио в формат для iPhone.", "media_transcode_failed"
        ) from exc
    await _enforce_limit(output, max_bytes)
    return output


async def _enforce_limit(path: Path, max_bytes: int | None) -> None:
    if max_bytes is None:
        return
    size = await _size(path)
    if size > max_bytes:
        await _unlink(path)
        raise PermanentJobError("Asset exceeds size limit", "asset_size_limit_exceeded")


async def _size(path: Path) -> int:
    try:
        stat = await asyncio.to_thread(path.stat)
    except FileNotFoundError:
        return 0
    return stat.st_size


async def _unlink(path: Path) -> None:
    await asyncio.to_thread(path.unlink, missing_ok=True)
