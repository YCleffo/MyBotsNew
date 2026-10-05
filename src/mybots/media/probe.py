"""ffprobe JSON adapter; no shell execution and bounded output."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any


class MediaProbeError(RuntimeError):
    pass


class MediaProbe:
    def __init__(self, ffprobe_bin: str = "ffprobe", timeout_seconds: float = 60.0) -> None:
        self.ffprobe_bin = ffprobe_bin
        self.timeout_seconds = timeout_seconds

    async def probe(self, path: Path) -> dict[str, Any]:
        process = await asyncio.create_subprocess_exec(
            self.ffprobe_bin,
            "-v",
            "error",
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
