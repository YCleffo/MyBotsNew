"""Async FFmpeg runner with deterministic argv and cancellation cleanup."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ProcessResult:
    returncode: int
    stderr: str


class FfmpegError(RuntimeError):
    pass


class FfmpegRunner:
    def __init__(self, ffmpeg_bin: str = "ffmpeg", timeout_seconds: float = 3600.0) -> None:
        self.ffmpeg_bin = ffmpeg_bin
        self.timeout_seconds = timeout_seconds

    async def run(self, args: list[str], *, output: Path | None = None) -> ProcessResult:
        if any("\x00" in arg for arg in args):
            raise ValueError("FFmpeg arguments must not contain NUL bytes")
        process = await asyncio.create_subprocess_exec(
            self.ffmpeg_bin,
            "-hide_banner",
            "-nostdin",
            *args,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(process.communicate(), self.timeout_seconds)
        except asyncio.CancelledError:
            process.kill()
            await process.wait()
            if output:
                await asyncio.to_thread(output.unlink, missing_ok=True)
            raise
        except TimeoutError as exc:
            process.kill()
            await process.wait()
            if output:
                await asyncio.to_thread(output.unlink, missing_ok=True)
            raise FfmpegError("ffmpeg timed out") from exc
        result = ProcessResult(process.returncode or 0, stderr[-8192:].decode(errors="replace"))
        if result.returncode != 0:
            if output:
                await asyncio.to_thread(output.unlink, missing_ok=True)
            raise FfmpegError(result.stderr)
        return result
