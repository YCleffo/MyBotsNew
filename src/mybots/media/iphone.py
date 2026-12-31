"""Convert downloaded media into iPhone-compatible formats with FFmpeg."""

from __future__ import annotations

import asyncio
from pathlib import Path

from mybots.core.errors import PermanentJobError
from mybots.downloads.quality import ShortEdge
from mybots.media.ffmpeg import FfmpegError, FfmpegRunner
from mybots.media.probe import LOCAL_FORMATS, MediaInspectionResult
from mybots.media.video import VideoEngine, VideoTask
from mybots.storage.service import StorageService

_COMPATIBLE_VIDEO_CODECS = {"h264"}
_COMPATIBLE_AUDIO_CODECS = {"aac"}
_COMPATIBLE_CONTAINERS = {"mp4", "mov"}


def _copy_audio(inspection: MediaInspectionResult) -> bool:
    # We map all audio tracks. An AAC first track can hide a second incompatible codec.
    return inspection.audio_codec in _COMPATIBLE_AUDIO_CODECS | {None} and all(
        track.get("codec_name") in _COMPATIBLE_AUDIO_CODECS
        for track in (inspection.raw_probe or {}).get("streams", [])
        if track.get("codec_type") == "audio"
    )


def _ready_mp4(source: Path, inspection: MediaInspectionResult) -> bool:
    """Avoid a second full file copy and probe for a streamable H.264 MP4."""
    if inspection.container not in _COMPATIBLE_CONTAINERS or inspection.mime_type not in (
        "video/mp4",
        None,
        "application/octet-stream",
    ):
        return False
    tracks = (inspection.raw_probe or {}).get("streams", [])
    if [stream.get("codec_type") for stream in tracks] not in (["video"], ["video", "audio"]):
        return False
    # Accept the common faststart layout only. Keep the existing remux path
    # for unusual boxes, QuickTime, multiple tracks or a trailing index.
    with source.open("rb") as stream:
        header = stream.read(128)
    offset = int.from_bytes(header[:4], "big")
    return (
        header[4:8] == b"ftyp"
        and header[8:12] in {b"isom", b"mp41", b"mp42", b"iso2"}
        and 16 <= offset <= len(header) - 8
        and header[offset + 4 : offset + 8] == b"moov"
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
    video: VideoEngine | None = None,
    short_edge: ShortEdge | None = None,
    preserve_original: bool = False,
) -> Path | None:
    """Return a converted temp path when the source is not iPhone-friendly."""
    if kind == "video":
        if inspection.video_codec is None:
            return None
        resize = (
            short_edge
            if short_edge and min(inspection.width or 0, inspection.height or 0) > short_edge
            else None
        )
        if preserve_original and not resize:
            return None
        if (
            not resize
            and inspection.video_codec in _COMPATIBLE_VIDEO_CODECS
            and inspection.pixel_format
            in {
                None,
                "yuv420p",
            }
        ):
            copy_audio = _copy_audio(inspection)
            if copy_audio and await asyncio.to_thread(_ready_mp4, source, inspection):
                return None
            result = await _remux_faststart(source, ffmpeg, storage, max_bytes, copy_audio)
            # If only faststart failed, the original MOV/MP4 is still playable.
            if result or (copy_audio and inspection.container in _COMPATIBLE_CONTAINERS):
                return result
        return await _transcode_video(
            source, ffmpeg, storage, max_bytes, video or VideoEngine(nvenc=True), resize
        )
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
    copy_audio: bool,
) -> Path | None:
    output = storage.temporary_path(".mp4")
    codecs = (
        ["-c", "copy"]
        if copy_audio
        else ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
    )
    try:
        await ffmpeg.run(
            [
                "-y",
                "-protocol_whitelist",
                "file",
                "-format_whitelist",
                LOCAL_FORMATS,
                "-i",
                str(source),
                "-map",
                "0:V:0",
                "-map",
                "0:a?",
                *codecs,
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
    video: VideoEngine,
    short_edge: ShortEdge | None,
) -> Path:
    output = storage.temporary_path(".mp4")
    try:
        await video.run(
            ffmpeg,
            source,
            output,
            VideoTask(
                kind="convert",
                short_edge=short_edge,
                limit=min(max_bytes or 2_000_000_000, 2_000_000_000),
            ),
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
