"""Single outbound PC connection. No durable queue, database or bot credentials on the PC."""

from __future__ import annotations

import asyncio
import math
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic

import structlog
from aiohttp import ClientWebSocketResponse, WSMsgType, web
from pydantic import SecretStr

from mybots.media.probe import MediaProbe, MediaProbeError, normalize_ffprobe
from mybots.media.video import VideoTask

log = structlog.get_logger(__name__)
CHUNK = 256 * 1024
MAX_TRANSFER = 256 * 1024 * 1024
ROUTE = "/v1/video"
Socket = web.WebSocketResponse | ClientWebSocketResponse


async def send_file(ws: Socket, path: Path, limit: int) -> None:
    size = (await asyncio.to_thread(path.stat)).st_size
    if not 0 < size <= limit:
        raise ValueError("Invalid video size")
    await ws.send_str(str(size))
    with path.open("rb") as stream:
        while size:
            chunk = await asyncio.to_thread(stream.read, min(size, CHUNK))
            if not chunk:
                raise ValueError("Incomplete file")
            await ws.send_bytes(chunk)
            size -= len(chunk)


async def receive_file(ws: Socket, path: Path, limit: int) -> None:
    remaining = int(await ws.receive_str())
    if not 0 < remaining <= limit:
        raise ValueError("Invalid transfer size")
    with path.open("xb") as stream:
        while remaining:
            chunk = await ws.receive_bytes()
            if not 0 < len(chunk) <= remaining:
                raise ValueError("Invalid chunk")
            await asyncio.to_thread(stream.write, chunk)
            remaining -= len(chunk)


@dataclass(slots=True)
class _Request:
    task: VideoTask
    source: Path
    output: Path
    result: asyncio.Future[bool]
    claimed: asyncio.Event = field(default_factory=asyncio.Event)
    transfer: asyncio.Task[None] | None = None

    def finish(self, ok: bool = False) -> None:
        self.claimed.set()
        if not self.result.done():
            self.result.set_result(ok)


class PcCoordinator:
    def __init__(self, token: SecretStr, ffprobe: str = "ffprobe") -> None:
        self._token = token
        self._probe = MediaProbe(ffprobe, timeout_seconds=10)
        self._pending: _Request | None = None
        self._connected = False
        self._seen = -math.inf
        self._idle_since: float | None = None
        self._until = 0.0
        self._auto = False

    def _ready(self) -> bool:
        now = monotonic()
        return (
            self._connected
            and now < self._until
            and now - self._seen < 7
            and self._idle_since is not None
            and (not self._auto or now - self._idle_since >= 15)
        )

    def command(self, name: str) -> str:
        now = monotonic()
        if name == "/pc_off":
            self._until = 0
            self._idle_since = None
            if job := self._pending:
                job.finish()
                if job.transfer:
                    job.transfer.cancel()
        elif name in ("/pc_on", "/pc_auto", "/pc_60"):
            self._until = now + 3600 if name == "/pc_60" else math.inf
            self._auto = name == "/pc_auto"
        if now >= self._until:
            mode = "выключена"
        elif math.isfinite(self._until):
            mode = f"разрешена ещё {math.ceil((self._until - now) / 60)} мин"
        else:
            mode = "авто после 15 с простоя" if self._auto else "разрешена при свободной GPU"
        if self._pending and not self._pending.result.done():
            state = "обработка видео"
        elif not self._connected:
            state = "нет связи"
        elif now >= self._until:
            state = "на связи, задания не передаются"
        else:
            state = "готов" if self._ready() else "ожидание свободной GPU"
        return f"Помощь ПК — {mode}.\nДомашний ПК — {state}."

    async def offer(self, task: VideoTask, source: Path, output: Path) -> bool:
        if self._pending or not self._ready():
            return False
        size = (await asyncio.to_thread(source.stat)).st_size
        if not 0 < size <= MAX_TRANSFER or self._pending or not self._ready():
            return False
        job = _Request(task, source, output, asyncio.get_running_loop().create_future())
        self._pending = job
        try:
            async with asyncio.timeout(5):
                await job.claimed.wait()
            async with asyncio.timeout(125):
                return await job.result
        except TimeoutError:
            return False
        finally:
            self._pending = None
            job.finish()
            if job.transfer and not job.transfer.done():
                job.transfer.cancel()

    async def _exchange(self, ws: web.WebSocketResponse, job: _Request) -> None:
        task = job.task
        # Use the storage sweep prefix so an abrupt shutdown cannot orphan the upload.
        temp = job.output.with_name(f"mybots-pc-{secrets.token_hex(16)}.mp4")
        try:
            async with asyncio.timeout(min(120, self._until - monotonic())):
                await ws.send_str(task.model_dump_json(exclude_none=True))
                await send_file(ws, job.source, MAX_TRANSFER)
                await receive_file(ws, temp, min(task.limit, MAX_TRANSFER))
                info = normalize_ffprobe(await self._probe.probe(temp, local_media=True))
                if (
                    info.container not in {"mov", "mp4"}
                    or info.video_codec != "h264"
                    or info.pixel_format != "yuv420p"
                    or info.audio_codec not in {None, "aac"}
                    or not info.duration_ms
                    or info.duration_ms < 0
                    or not info.width
                    or not info.height
                ):
                    raise ValueError("Invalid PC result")
                if task.short_edge and min(info.width, info.height) > task.short_edge:
                    raise ValueError("PC result exceeds requested video resolution")
                if task.kind == "note" and (
                    info.width != 640
                    or info.height != 640
                    or info.duration_ms > min(60000, math.ceil((task.duration + 1 / 30) * 1000))
                ):
                    raise ValueError("Invalid video note")
                if job.result.done() or monotonic() >= self._until:
                    return
                temp.replace(job.output)
                job.finish(True)
        finally:
            temp.unlink(missing_ok=True)

    async def _connect(self, request: web.Request) -> web.WebSocketResponse:
        auth = request.headers.get("Authorization", "").encode()
        if not secrets.compare_digest(auth, b"Bearer " + self._token.get_secret_value().encode()):
            raise web.HTTPUnauthorized()
        if self._connected:
            raise web.HTTPConflict()
        ws = web.WebSocketResponse(max_msg_size=CHUNK + 16, compress=False, heartbeat=15)
        self._connected = True
        try:
            await ws.prepare(request)
            while not ws.closed:
                msg = await ws.receive(timeout=12)
                if msg.type != WSMsgType.TEXT or msg.data not in {"idle", "busy", "ping"}:
                    break
                now = monotonic()
                if msg.data != "idle" or now >= self._until:
                    self._idle_since = None
                elif self._idle_since is None or now - self._seen >= 7:
                    self._idle_since = now
                self._seen = now
                job = self._pending
                if job and not job.result.done() and self._ready():
                    job.claimed.set()
                    self._idle_since = None
                    job.transfer = asyncio.create_task(self._exchange(ws, job))
                    await job.transfer
                else:
                    if job:
                        job.finish()
                    await ws.send_str("pause" if now >= self._until else "check")
        except (OSError, ValueError, TypeError, MediaProbeError, TimeoutError):
            log.warning("pc_connection_interrupted")
        finally:
            self._connected = False
            self._idle_since = None
            if self._pending:
                self._pending.finish()
            await ws.close()
        return ws

    def application(self) -> web.Application:
        app = web.Application()
        app.router.add_get(ROUTE, self._connect)
        return app

    async def start(self) -> web.AppRunner:
        runner = web.AppRunner(self.application(), access_log=None, shutdown_timeout=3)
        await runner.setup()
        try:
            await web.TCPSite(runner, "0.0.0.0", 8091).start()
        except BaseException:
            await runner.cleanup()
            raise
        return runner
