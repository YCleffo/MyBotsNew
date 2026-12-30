"""Outbound only. Run with compose.pc.yaml, independently from the Telegram process."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import structlog
from aiohttp import ClientError, ClientSession, ClientWebSocketResponse

from mybots.config import MediaSettings
from mybots.media.ffmpeg import FfmpegError, FfmpegRunner
from mybots.media.helper import CHUNK, MAX_TRANSFER, ROUTE, receive_file, send_file
from mybots.media.video import VideoEngine, VideoTask

log = structlog.get_logger(__name__)


def idle_sample(sample: str) -> bool:
    try:
        load, free, encoder, decoder = (int(v) for v in sample.strip().split(","))
    except ValueError:
        return False
    return free >= 2048 and 0 <= load < 20 and 0 <= encoder < 10 and 0 <= decoder < 10


async def idle() -> bool:
    proc = await asyncio.create_subprocess_exec(
        "nvidia-smi",
        "-i",
        "0",
        "--query-gpu=utilization.gpu,memory.free,utilization.encoder,utilization.decoder",
        "--format=csv,noheader,nounits",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(4):
            output, _ = await proc.communicate()
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    return proc.returncode == 0 and idle_sample(output.decode(errors="replace"))


async def _encode(
    ws: ClientWebSocketResponse,
    engine: VideoEngine,
    task: VideoTask,
    available: Callable[[], Awaitable[bool]],
) -> None:
    with TemporaryDirectory(prefix="mybots-") as tmp:
        source, output = Path(tmp, "input"), Path(tmp, "output.mp4")
        await receive_file(ws, source, MAX_TRANSFER)
        if not await available():
            raise ValueError("GPU busy")
        # A disconnect or /pc_off cancels FFmpeg even while it is encoding.
        async with asyncio.TaskGroup() as group:
            render = group.create_task(
                engine.run(FfmpegRunner(timeout_seconds=110), source, output, task)
            )
            closed = group.create_task(ws.receive())
            await asyncio.wait((render, closed), return_when=asyncio.FIRST_COMPLETED)
            if closed.done():
                render.cancel()
                return
            closed.cancel()
        await send_file(ws, output, min(task.limit, MAX_TRANSFER))


async def serve(
    ws: ClientWebSocketResponse,
    engine: VideoEngine,
    available: Callable[[], Awaitable[bool]] = idle,
    interval: float = 2,
) -> None:
    paused = True
    while not ws.closed:
        state = "ping" if paused else "idle" if await available() else "busy"
        await ws.send_str(state)
        async with asyncio.timeout(12):
            response = await ws.receive_str()
        if response in {"pause", "check"}:
            paused = response == "pause"
            await asyncio.sleep(interval)
            continue
        if state != "idle":
            raise ValueError("Unexpected task")
        task = VideoTask.model_validate_json(response)
        if task.limit > MAX_TRANSFER:
            task = task.model_copy(update={"limit": MAX_TRANSFER})
        async with asyncio.timeout(120):
            await _encode(ws, engine, task, available)


def endpoint(url: str) -> str:
    parts = urlsplit(url)
    if (
        parts.scheme != "wss"
        or not parts.hostname
        or parts.username is not None
        or parts.query
        or parts.fragment
        or parts.path not in ("", "/")
    ):
        raise ValueError("PC_SERVER must be a wss:// host without credentials or path")
    return url.rstrip("/") + ROUTE


async def main() -> None:
    url = endpoint(os.environ["PC_SERVER"])
    token = os.environ["PC_TOKEN"]
    if len(token) < 32:
        raise ValueError("PC_TOKEN is too short")
    engine = await VideoEngine.create(MediaSettings(require_gpu=True), 1)
    async with ClientSession(trust_env=False) as session:
        while True:
            try:
                async with session.ws_connect(
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    heartbeat=15,
                    max_msg_size=CHUNK + 16,
                ) as ws:
                    log.info("pc_connected")
                    await serve(ws, engine)
            except (ClientError, OSError, ValueError, TypeError, FfmpegError, ExceptionGroup):
                log.warning("pc_reconnecting")
            await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())
