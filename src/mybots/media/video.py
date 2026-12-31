"""One bounded video encoder shared by downloads, Telegram and the editor."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, Protocol

import structlog
from pydantic import BaseModel, ConfigDict, Field

from mybots.config import MediaSettings
from mybots.downloads.quality import ShortEdge
from mybots.media.ffmpeg import FfmpegError, FfmpegRunner
from mybots.media.probe import (
    LOCAL_FORMATS,
    MediaInspectionResult,
    MediaProbe,
    MediaProbeError,
    normalize_ffprobe,
)

log = structlog.get_logger(__name__)
Mode = Literal["cuda", "nvenc", "cpu"]
_DECODERS = {"h264", "hevc", "vp8", "vp9", "av1", "mpeg2video"}


class VideoTask(BaseModel):
    """Only named operations and bounded numbers can cross the helper boundary."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    kind: Literal["note", "convert"]
    start: float = Field(default=0, ge=0, le=86400)
    duration: float = Field(default=60, ge=1 / 30, le=60)
    rate: int = Field(default=1500, ge=128, le=2500)
    short_edge: ShortEdge | None = None
    limit: int = Field(default=2_000_000_000, gt=0, le=2_000_000_000)

    def arguments(self, source: Path, output: Path, mode: Mode) -> list[str]:
        if self.kind == "note":
            from mybots.media.video_note import note_arguments

            return note_arguments(source, output, self.start, self.duration, self.rate, mode)
        resize: list[str] = []
        if edge := self.short_edge:
            # Expressions run after FFmpeg autorotation. -2 preserves the aspect
            # ratio and rounds the other dimension to an even number for H.264.
            dims = f"w='if(gte(iw,ih),-2,{edge})':h='if(gte(iw,ih),{edge},-2)'"
            resize = [
                "-vf",
                f"scale_cuda={dims}:format=nv12" if mode == "cuda" else f"scale={dims}",
            ]
        return [
            "-loglevel",
            "error",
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
            *resize,
            *h264(mode, quality=23 if self.short_edge == 360 else 21 if resize else 19),
            "-c:a",
            "aac",
            "-b:a",
            "128k" if self.short_edge == 360 else "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            "-fs",
            str(self.limit + 1),
            "-f",
            "mp4",
            str(output),
        ]


class VideoHelper(Protocol):
    async def offer(self, task: VideoTask, source: Path, output: Path) -> bool: ...


def h264(mode: Mode, *, quality: int = 21) -> list[str]:
    if mode == "cpu":
        return [
            "-c:v",
            "libx264",
            "-threads:v",
            "2",
            "-preset",
            "medium" if quality == 19 else "veryfast",
            "-crf",
            "18" if quality == 19 else str(quality),
            "-pix_fmt",
            "yuv420p",
        ]
    return [
        "-c:v",
        "h264_nvenc",
        "-preset",
        "p4",
        "-rc",
        "vbr",
        "-cq",
        str(quality),
        "-b:v",
        "0",
        *(["-pix_fmt", "yuv420p"] if mode == "nvenc" else []),
    ]


async def nvenc_available(binary: str) -> bool:
    """A compiled encoder can still be missing a device, driver or video libraries."""
    try:
        await FfmpegRunner(binary, timeout_seconds=12).run(
            [
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=black:s=256x256:d=0.1",
                "-frames:v",
                "1",
                *h264("nvenc"),
                "-f",
                "null",
                "-",
            ]
        )
    except (OSError, FfmpegError):
        return False
    return True


def cuda_input(info: MediaInspectionResult, *, square: bool) -> list[str] | None:
    """Only crop on the decoder when the stored pixels match display orientation."""
    width, height = info.width, info.height
    if (
        not width
        or not height
        or info.video_codec not in _DECODERS
        or info.pixel_format != "yuv420p"
    ):
        return None
    streams: list[dict[str, Any]] = (info.raw_probe or {}).get("streams", [])
    video = next((v for v in streams if v.get("codec_type") == "video"), dict[str, Any]())
    if video.get("side_data_list") or video.get("tags", {}).get("rotate"):
        return None
    args = ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]
    if not square:
        return args
    if (
        video.get("sample_aspect_ratio", "1:1") not in {"1:1", "0:1", "N/A"}
        or width % 2
        or height % 2
    ):
        return None
    edge = min(width, height)
    top, left = (height - edge) // 4 * 2, (width - edge) // 4 * 2
    margins = f"{top}x{height - edge - top}x{left}x{width - edge - left}"
    return [*args, "-c:v", f"{info.video_codec}_cuvid", "-crop", margins, "-resize", "640x640"]


class VideoEngine:
    def __init__(
        self,
        *,
        nvenc: bool = False,
        required: bool = False,
        concurrency: int = 1,
        ffprobe_bin: str = "ffprobe",
        helper: VideoHelper | None = None,
    ) -> None:
        self.nvenc = nvenc
        self.required = required
        self.helper = helper
        self.probe = MediaProbe(ffprobe_bin, timeout_seconds=30)
        self._slots = asyncio.Semaphore(concurrency)

    @classmethod
    async def create(
        cls, media: MediaSettings, concurrency: int, helper: VideoHelper | None = None
    ) -> VideoEngine:
        enabled = media.preferred_video_backend != "cpu"
        available = enabled and await nvenc_available(media.ffmpeg_bin)
        if media.require_gpu and not available:
            raise RuntimeError("MEDIA_REQUIRE_GPU requires a working local H.264 NVENC encoder")
        log.info(
            "video_encoder_ready",
            local="nvenc" if available else "cpu",
            preferred=media.preferred_video_backend,
            concurrency=concurrency,
            helper=helper is not None,
        )
        return cls(
            nvenc=available,
            required=media.require_gpu,
            concurrency=concurrency,
            ffprobe_bin=media.ffprobe_bin,
            helper=helper if enabled else None,
        )

    async def run(self, runner: FfmpegRunner, source: Path, output: Path, task: VideoTask) -> None:
        if self.helper and await self.helper.offer(task, source, output):
            log.info("video_encoded", backend="helper", operation=task.kind)
            return
        await self._local(
            runner, source, output, task.kind, lambda mode: task.arguments(source, output, mode)
        )

    async def edit(
        self, runner: FfmpegRunner, source: Path, output: Path, args: Callable[[Mode], list[str]]
    ) -> None:
        await self._local(runner, source, output, "edit", args)

    async def _local(
        self,
        runner: FfmpegRunner,
        source: Path,
        output: Path,
        kind: str,
        args: Callable[[Mode], list[str]],
    ) -> None:
        if self.nvenc:
            async with self._slots:
                hardware: list[str] | None = None
                try:
                    info = normalize_ffprobe(await self.probe.probe(source, local_media=True))
                    hardware = cuda_input(info, square=kind == "note")
                except MediaProbeError:
                    pass
                for mode in ("cuda", "nvenc"):
                    if mode == "cuda" and not hardware:
                        continue
                    cmd = args(mode)
                    if mode == "cuda" and hardware:
                        index = cmd.index("-i")
                        if kind == "edit":
                            hardware = ["-hwaccel", "cuda", "-hwaccel_output_format", "nv12"]
                        cmd[index:index] = hardware
                    try:
                        await runner.run(cmd, output=output)
                        log.info("video_encoded", backend=mode, operation=kind)
                        return
                    except FfmpegError:
                        log.warning("video_backend_failed", backend=mode, operation=kind)
                        await asyncio.to_thread(output.unlink, missing_ok=True)
                        if mode == "nvenc" and self.required:
                            raise
        if self.required:
            raise FfmpegError("GPU required but unavailable")
        async with self._slots:
            await runner.run(args("cpu"), output=output)
        log.info("video_encoded", backend="cpu", operation=kind)
