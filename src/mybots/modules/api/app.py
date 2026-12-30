"""Minimal public surface. Serve the generated UI and authenticated API on one origin."""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlsplit

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from mybots.auth.errors import AuthError
from mybots.core.errors import (
    InputSizeLimitError,
    MyBotsError,
    SourceNotSupportedError,
    UrlExtractionError,
)
from mybots.modules.api import accounts, files, operations
from mybots.workspace.assets import CHUNK
from mybots.workspace.contracts import Problem, ProblemDetail
from mybots.workspace.runtime import Workspace

log = structlog.get_logger(__name__)
_CSP = (
    "default-src 'none'; base-uri 'none'; form-action 'none'; object-src 'none'; "
    "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org; "
    "script-src 'self' https://telegram.org; style-src 'self' 'unsafe-inline'; "
    "font-src 'self'; img-src 'self' data: blob:; connect-src 'self'; media-src 'self' blob:; worker-src 'self' blob:"
)


def error(message: str, status: int, code: str) -> JSONResponse:
    return JSONResponse(ProblemDetail(detail=message, code=code).model_dump(), status_code=status)


class RateLimit:
    def __init__(self) -> None:
        self.windows: OrderedDict[tuple[str, str], tuple[float, int]] = OrderedDict()

    def allow(self, request: Request, *, tunnel: bool) -> bool:
        group = request.url.path
        maximum = {
            "/api/auth": 30,
            "/api/public": 30,
            "/api/search": 12,
            "/api/submit": 30,
            "/api/safe/recover": 5,
            "/api/safe/reset": 10,
            "/api/safe/unlock": 10,
            "/api/uploads": 60,
            "/api/archive": 20,
            "/api/shares": 40,
        }.get(group)
        if maximum is None or request.method == "GET":
            return True
        remote = request.client.host if request.client else "local"
        key = ((request.headers.get("cf-connecting-ip", remote) if tunnel else remote)[:64], group)
        now = time.monotonic()
        start, n = self.windows.pop(key, (now, 0))
        if now - start > 60:
            start, n = now, 0
        self.windows[key] = (start, n + 1)
        if len(self.windows) > 10000:
            self.windows.popitem(last=False)
        return n < maximum


def create_app(ws: Workspace | None = None, *, root: Path | None = None) -> FastAPI:
    app = FastAPI(
        title="MyBots",
        version="23.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        separate_input_output_schemas=True,
    )
    app.state.workspace = ws
    limits = RateLimit()

    @app.exception_handler(Problem)
    async def problem(_: Request, exc: Problem) -> JSONResponse:
        return error(str(exc), exc.status, exc.code)

    @app.exception_handler(MyBotsError)
    async def domain_error(_: Request, exc: MyBotsError) -> JSONResponse:
        if isinstance(exc, AuthError):
            return error(
                "Откройте приложение заново через меню Telegram или команду /browser.",
                401,
                "session",
            )
        if isinstance(exc, (SourceNotSupportedError, InputSizeLimitError, UrlExtractionError)):
            return error("Проверьте формат ссылки и доступность источника.", 400, "bad_url")
        return error("Источник сейчас недоступен. Повторите позже.", 503, "upstream")

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, _exc: RequestValidationError) -> JSONResponse:
        return error("Проверьте заполнение полей.", 422, "validation")

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        if ws is None:
            return error("Приложение не подключено.", 503, "offline")
        base = ws.base
        host = request.headers.get("host", "").lower().split(":")[0]
        local = host in ("localhost", "127.0.0.1")
        if not local and (
            not base or request.headers.get("host", "").lower() != urlsplit(base).netloc.lower()
        ):
            return error("Адрес недоступен.", 421, "host")
        if request.method not in ("GET", "HEAD"):
            if (
                not base
                or request.headers.get("origin") != base
                or request.headers.get("x-mybots") != "1"
            ):
                return error("Откройте приложение через меню Telegram.", 403, "origin")
            size = request.headers.get("content-length", "0")
            limit = CHUNK if path.startswith("/api/uploads/") else 65536
            if (
                not size.isdecimal()
                or len(size) > 10
                or int(size) > limit
                or request.headers.get("transfer-encoding")
            ):
                return error("Слишком большой запрос.", 413, "size")
            if not limits.allow(request, tunnel=ws.ops.settings.webapp.quick_tunnel):
                return error("Слишком много запросов. Подождите минуту.", 429, "slow_down")
        try:
            response = await call_next(request)
        except Exception as exc:
            # Never include request bodies, bearer links, query strings or SQL values.
            log.error("miniapp_request_failed", kind=type(exc).__name__, method=request.method)
            response = error("Не удалось выполнить операцию. Повторите позже.", 500, "server")
        response.headers["Cache-Control"] = (
            "public,max-age=31536000,immutable"
            if path.startswith("/assets/") and response.status_code == 200
            else "private,no-store"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = _CSP
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        return response

    for router in (accounts.api, files.api, operations.api):
        app.include_router(
            router,
            prefix="/api",
            responses={
                400: {"model": ProblemDetail},
                401: {"model": ProblemDetail},
                403: {"model": ProblemDetail},
                422: {"model": ProblemDetail},
            },
        )
    if root:
        app.mount("/", StaticFiles(directory=root, html=True), name="web")
    return app
