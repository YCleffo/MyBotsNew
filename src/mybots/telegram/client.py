"""Thin async client for the Telegram Bot API, including local Bot API servers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import httpx
from pydantic import SecretStr

from mybots.telegram.errors import TelegramApiError, TelegramTransportError


class TelegramBotApiClient:
    def __init__(
        self,
        *,
        base_url: str,
        token: SecretStr,
        timeout_seconds: int = 120,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds))
        self._owns_client = client is None

    @property
    def safe_base_url(self) -> str:
        return self._base_url

    def _url(self, method: str) -> str:
        # Token only exists at the HTTP boundary.  Never log this URL.
        return f"{self._base_url}/bot{self._token.get_secret_value()}/{method}"

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def call(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        try:
            response = await self._client.post(self._url(method), json=payload or {})
        except httpx.HTTPError as exc:
            raise self._transport_error(exc) from None
        return self._decode(response)

    async def call_multipart(
        self, method: str, data: dict[str, Any], files: dict[str, tuple[str, Any, str | None]]
    ) -> Any:
        try:
            response = await self._client.post(self._url(method), data=data, files=files)
        except httpx.HTTPError as exc:
            raise self._transport_error(exc) from None
        return self._decode(response)

    @staticmethod
    def _transport_error(exc: httpx.HTTPError) -> TelegramTransportError:
        before_send = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
        return TelegramTransportError(type(exc).__name__, outcome_unknown=not before_send)

    def _decode(self, response: httpx.Response) -> Any:
        try:
            decoded = response.json()
        except ValueError:
            decoded = {}
        body = cast(dict[str, Any], decoded) if isinstance(decoded, dict) else {}
        if "ok" not in body and (response.is_success or response.status_code >= 500):
            raise TelegramTransportError("unconfirmed API response", outcome_unknown=True)
        if response.is_error or not body.get("ok", False):
            parameters = cast(dict[str, Any], body.get("parameters", {}))
            retry_after = parameters.get("retry_after")
            # Only expose fixed local labels, never a remote description.
            description = body.get("description")
            label = "request failed"
            if description == "Bad Request: message to delete not found":
                label = "message to delete not found"
            elif description == "Bad Request: message to edit not found":
                label = "message to edit not found"
            elif isinstance(description, str) and description.startswith(
                "Bad Request: message is not modified"
            ):
                label = "message not modified"
            raise TelegramApiError(
                response.status_code,
                label,
                int(retry_after) if retry_after else None,
            )
        return body.get("result")

    async def download_file(self, file_path: str) -> AsyncIterator[bytes]:
        if not file_path or file_path.startswith(("/", "\\")) or ".." in Path(file_path).parts:
            raise TelegramTransportError("invalid file path returned by Telegram")
        url = f"{self._base_url}/file/bot{self._token.get_secret_value()}/{file_path}"
        try:
            async with self._client.stream("GET", url) as response:
                if response.is_error:
                    raise TelegramApiError(response.status_code, "file download failed")
                async for chunk in response.aiter_bytes():
                    yield chunk
        except httpx.HTTPError as exc:
            raise TelegramTransportError(type(exc).__name__) from None
