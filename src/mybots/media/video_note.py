"""Turn a local video segment into a validated Telegram video note."""

from __future__ import annotations

import asyncio
import math
from pathlib import Path

from mybots.media.ffmpeg import FfmpegError, FfmpegRunner
from mybots.media.probe import (
    MediaInspectionResult,
    MediaProbe,
    MediaProbeError,
    normalize_ffprobe,
)
from mybots.media.video import Mode, VideoEngine, VideoTask, h264

MAX_DURATION_SECONDS = 60
MAX_BYTES = 12 * 1024 * 1024
SIDE_PX = 640
_FPS = 30
_AUDIO_KBPS = 64

# Accept files, never playlists or image sequences. Uppercase V below excludes album art.
_INPUT_FORMATS = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,flv,mpegts,mpeg,ogg,asf"
# Crop in display coordinates before scaling so anamorphic sources stay proportional.
# Telegram applies the round mask during playback.
_FILTER = (
    "crop=w='trunc(min(iw,ih/if(sar,sar,1))/2)*2':h='trunc(min(iw*if(sar,sar,1),ih)/2)*2',"
    f"fps={_FPS},scale={SIDE_PX}:{SIDE_PX}:flags=lanczos,setsar=1,format=yuv420p"
)


class VideoNoteError(ValueError):
    """A user-facing error without files, remote URLs or subprocess diagnostics."""


class VideoNoteEncoder:
    def __init__(
        self,
        ffmpeg_bin: str = "ffmpeg",
        ffprobe_bin: str = "ffprobe",
        *,
        video: VideoEngine | None = None,
    ) -> None:
        self._video = video or VideoEngine()
        self._runner = FfmpegRunner(ffmpeg_bin, timeout_seconds=300)
        self._probe = MediaProbe(ffprobe_bin, timeout_seconds=30)

    async def encode(
        self,
        source: Path,
        output: Path,
        *,
        start_seconds: float = 0,
        duration_seconds: float = MAX_DURATION_SECONDS,
    ) -> MediaInspectionResult:
        """Write an MP4 to a fresh path or an empty StorageService staging file."""
        if not math.isfinite(start_seconds) or not 0 <= start_seconds <= 86400:
            raise VideoNoteError("Укажите время начала кружочка в пределах первых 24 часов.")
        if not 1 / _FPS <= duration_seconds <= MAX_DURATION_SECONDS:
            raise VideoNoteError("Длительность кружочка должна быть от одного кадра до 60 секунд.")
        source, output = await asyncio.to_thread(self._prepare_paths, source, output)
        try:
            # Budget for two seconds of VBV, audio and MP4 overhead. Prefer reducing
            # bitrate over truncating the requested segment with FFmpeg's -fs.
            kbps = min(
                2500,
                int((MAX_BYTES - 128 * 1024) * 8 / (duration_seconds + 2) / 1000) - _AUDIO_KBPS,
            )
            for rate in (kbps, kbps * 3 // 4):
                task = VideoTask(
                    kind="note",
                    start=start_seconds,
                    duration=duration_seconds,
                    rate=rate,
                    limit=MAX_BYTES,
                )
                await self._video.run(self._runner, source, output, task)
                if (await asyncio.to_thread(output.stat)).st_size > MAX_BYTES:
                    continue
                return await self._inspect(output, duration_seconds)
            raise VideoNoteError(
                "Не удалось сжать кружочек до 12 МиБ. Выберите более короткий отрезок."
            )
        except BaseException as exc:
            await asyncio.to_thread(output.unlink, missing_ok=True)
            if isinstance(exc, (FfmpegError, MediaProbeError)):
                raise VideoNoteError(
                    "Не удалось сделать кружочек. Пришлите другой видеофайл."
                ) from None
            raise

    @staticmethod
    def _prepare_paths(source: Path, output: Path) -> tuple[Path, Path]:
        if not source.is_file() or not source.stat().st_size:
            raise VideoNoteError("Исходный видеофайл не найден или пуст.")
        if output.is_symlink() or (
            output.exists() and (not output.is_file() or output.stat().st_size)
        ):
            raise FileExistsError("Для кружочка нужен отдельный пустой файл.")
        output.parent.mkdir(parents=True, exist_ok=True)
        return source.absolute(), output.absolute()

    async def _inspect(self, output: Path, duration: float) -> MediaInspectionResult:
        raw = await self._probe.probe(output)
        inspection = normalize_ffprobe(raw, "video/mp4")
        raw["format"].pop("filename", None)
        if not inspection.video_codec or not inspection.duration_ms:
            raise VideoNoteError("В выбранном отрезке нет видео. Проверьте время начала.")
        # A fractional end time is rounded to the nearest frame.
        max_ms = min(MAX_DURATION_SECONDS * 1000, math.ceil(1000 * (duration + 1 / _FPS)))
        if (
            inspection.container not in {"mov", "mp4"}
            or inspection.width != SIDE_PX
            or inspection.height != SIDE_PX
            or inspection.video_codec != "h264"
            or inspection.pixel_format != "yuv420p"
            or inspection.audio_codec not in {None, "aac"}
            or not 0 < inspection.duration_ms <= max_ms
        ):
            raise VideoNoteError("Готовый кружочек не прошёл проверку формата или длительности.")
        return inspection


def note_arguments(
    source: Path, output: Path, start: float, duration: float, rate: int, mode: Mode
) -> list[str]:
    return [
        "-loglevel",
        "error",
        "-nostats",
        "-y",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        _INPUT_FORMATS,
        "-ss",
        f"{start:.6f}",
        "-i",
        str(source),
        "-map",
        "0:V:0",
        "-map",
        "0:a:0?",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-t",
        f"{duration:.6f}",
        "-vf",
        f"fps={_FPS},setsar=1" if mode == "cuda" else _FILTER,
        *h264(mode),
        "-maxrate",
        f"{rate}k",
        "-bufsize",
        f"{2 * rate}k",
        "-c:a",
        "aac",
        "-b:a",
        f"{_AUDIO_KBPS}k",
        "-ac",
        "2",
        "-ar",
        "48000",
        "-movflags",
        "+faststart",
        "-f",
        "mp4",
        str(output),
    ]
