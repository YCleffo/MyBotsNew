"""Run HTTP beside the sole polling owner. Changes of tunnel address do not restart workers."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Generator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import cast

import httpx
import structlog
import uvicorn

from mybots.modules.api.app import create_app
from mybots.workspace.assets import cleanup
from mybots.workspace.runtime import Workspace

log = structlog.get_logger(__name__)
_METRICS = "http://mybots-tunnel:20241"


class EmbeddedServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self) -> Generator[None, None, None]:
        # Shutdown is owned by the Telegram polling process.
        yield


async def _origin(client: httpx.AsyncClient, ws: Workspace) -> str:
    if not ws.ops.settings.webapp.quick_tunnel:
        return (ws.ops.settings.webapp.public_url or "").rstrip("/")
    (await client.get(_METRICS + "/ready")).raise_for_status()
    info = (await client.get(_METRICS + "/quicktunnel")).raise_for_status().json()
    host = str(info["hostname"]).removeprefix("https://").rstrip("/").lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]\.trycloudflare\.com", host):
        raise ValueError("Invalid tunnel hostname")
    return "https://" + host


async def _menu(ws: Workspace) -> None:
    verified = ""
    next_check = 0.0
    delay = 2
    failures = 0
    async with httpx.AsyncClient(timeout=8, follow_redirects=False, trust_env=False) as client:
        while True:
            try:
                if not ws.bot:
                    ws.bot = (await ws.gateway.get_me()).username or ""
                base = await _origin(client, ws)
                if not base or not ws.bot:
                    raise RuntimeError("Incomplete launch address")
                ws.base = base
                if verified != base or time.monotonic() > next_check:
                    launch = (await client.get(base + "/api/launch")).raise_for_status()
                    data = cast(dict[str, object], launch.json())
                    if data.get("bot") != ws.bot or data.get("api_version") != "23":
                        raise RuntimeError("Launch version mismatch")
                    home = (await client.get(base + "/")).raise_for_status()
                    if 'id="app"' not in home.text:
                        raise RuntimeError("UI not available")
                    url = base + "/"
                    if await ws.gateway.menu_url() != url:
                        await ws.gateway.set_menu_url(url)
                        if await ws.gateway.menu_url() != url:
                            raise RuntimeError("Menu was not confirmed")
                    if verified != base or failures:
                        log.info("miniapp_menu_verified", address=base)
                    verified = base
                    next_check = time.monotonic() + 300
                failures = 0
                delay = 15 if ws.ops.settings.webapp.quick_tunnel else 120
            except Exception as exc:
                failures += 1
                if failures in (1, 3) or failures % 10 == 0:
                    log.warning(
                        "miniapp_menu_retry",
                        reason=type(exc).__name__,
                        attempt=failures,
                        status=exc.response.status_code
                        if isinstance(exc, httpx.HTTPStatusError)
                        else None,
                    )
                delay = min(60, 2 ** min(failures, 6))
            await asyncio.sleep(delay)


async def _maintenance(ws: Workspace) -> None:
    while True:
        try:
            await cleanup(ws)
        except Exception as exc:
            log.warning("miniapp_cleanup_delayed", reason=type(exc).__name__)
        await asyncio.sleep(1800)


async def serve(ws: Workspace) -> None:
    cfg = ws.ops.settings.webapp
    web = Path("/app/web")
    app = create_app(ws, root=web)
    server = EmbeddedServer(
        uvicorn.Config(
            app,
            host="0.0.0.0",
            port=cfg.port,
            access_log=False,
            log_config=None,
            server_header=False,
            proxy_headers=False,
            limit_concurrency=100,
            ws="none",
            timeout_graceful_shutdown=8,
            timeout_keep_alive=10,
        )
    )
    http = asyncio.create_task(server.serve(), name="miniapp-http")
    tasks = [asyncio.create_task(_maintenance(ws), name="upload-cleanup")]
    try:
        tasks.append(asyncio.create_task(_menu(ws), name="miniapp-menu"))
        await asyncio.shield(http)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        server.should_exit = True
        with suppress(asyncio.CancelledError):
            await http
