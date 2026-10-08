"""Replaceable TelegramGateway built on the thin Bot API client."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any, cast

from mybots.telegram.client import TelegramBotApiClient
from mybots.telegram.models import TelegramUpdate, TelegramUser, parse_update, parse_user


class TelegramGateway:
    def __init__(self, client: TelegramBotApiClient) -> None:
        self._client = client

    async def close(self) -> None:
        await self._client.close()

    async def get_me(self) -> TelegramUser:
        result = await self._client.call("getMe")
        assert isinstance(result, dict)
        return parse_user(cast(dict[str, Any], result))

    async def get_updates(
        self, *, offset: int | None = None, poll_timeout: int = 50
    ) -> list[TelegramUpdate]:
        payload: dict[str, Any] = {"timeout": poll_timeout, "allowed_updates": ["message"]}
        if offset is not None:
            payload["offset"] = offset
        result = await self._client.call("getUpdates", payload)
        return [
            parse_update(cast(dict[str, Any], item)) for item in result if isinstance(item, dict)
        ]

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
    ) -> Any:
        return await self._client.call(
            "sendMessage",
            self._message_payload(chat_id, text, reply_to_message_id, message_thread_id),
        )

    async def send_chat_action(
        self, chat_id: int, action: str, *, message_thread_id: int | None = None
    ) -> Any:
        payload: dict[str, Any] = {"chat_id": chat_id, "action": action}
        if message_thread_id is not None:
            payload["message_thread_id"] = message_thread_id
        return await self._client.call("sendChatAction", payload)

    async def get_file(self, file_id: str) -> Any:
        return await self._client.call("getFile", {"file_id": file_id})

    async def download_file(self, file_path: str) -> AsyncIterator[bytes]:
        async for chunk in self._client.download_file(file_path):
            yield chunk

    async def send_photo(
        self,
        chat_id: int,
        path: Path,
        *,
        caption: str | None = None,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
    ) -> Any:
        return await self._send_file(
            "sendPhoto", "photo", chat_id, path, caption, reply_to_message_id, message_thread_id
        )

    async def send_video(
        self,
        chat_id: int,
        path: Path,
        *,
        caption: str | None = None,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
    ) -> Any:
        return await self._send_file(
            "sendVideo", "video", chat_id, path, caption, reply_to_message_id, message_thread_id
        )

    async def send_audio(
        self,
        chat_id: int,
        path: Path,
        *,
        caption: str | None = None,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
        duration: int | None = None,
        title: str | None = None,
        performer: str | None = None,
    ) -> Any:
        extra = {
            k: v
            for k, v in {"duration": duration, "title": title, "performer": performer}.items()
            if v is not None
        }
        return await self._send_file(
            "sendAudio",
            "audio",
            chat_id,
            path,
            caption,
            reply_to_message_id,
            message_thread_id,
            extra,
        )

    async def send_document(
        self,
        chat_id: int,
        path: Path,
        *,
        caption: str | None = None,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
    ) -> Any:
        return await self._send_file(
            "sendDocument",
            "document",
            chat_id,
            path,
            caption,
            reply_to_message_id,
            message_thread_id,
        )

    async def send_video_note(
        self,
        chat_id: int,
        path: Path,
        *,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
    ) -> Any:
        return await self._send_file(
            "sendVideoNote",
            "video_note",
            chat_id,
            path,
            None,
            reply_to_message_id,
            message_thread_id,
        )

    async def send_media_group(
        self,
        chat_id: int,
        media: Sequence[dict[str, Any]],
        paths: Sequence[Path],
        *,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
    ) -> Any:
        if not 2 <= len(media) <= 10 or len(media) != len(paths):
            raise ValueError("sendMediaGroup requires 2-10 matching media entries and paths")
        payload: dict[str, Any] = {"chat_id": chat_id, "media": json.dumps(list(media))}
        if reply_to_message_id is not None:
            payload["reply_parameters"] = json.dumps(
                {"message_id": reply_to_message_id, "allow_sending_without_reply": True}
            )
        if message_thread_id is not None:
            payload["message_thread_id"] = message_thread_id
        with _open_files(paths) as opened:
            files: dict[str, tuple[str, Any, str | None]] = {
                f"file{i}": (path.name, handle, None)
                for i, (path, handle) in enumerate(zip(paths, opened, strict=True))
            }
            return await self._client.call_multipart("sendMediaGroup", payload, files)

    async def _send_file(
        self,
        method: str,
        field: str,
        chat_id: int,
        path: Path,
        caption: str | None,
        reply_to_message_id: int | None,
        message_thread_id: int | None,
        extra: dict[str, Any] | None = None,
    ) -> Any:
        payload = self._message_payload(chat_id, caption, reply_to_message_id, message_thread_id)
        if isinstance(payload.get("reply_parameters"), dict):
            payload["reply_parameters"] = json.dumps(payload["reply_parameters"])
        if caption is None:
            payload.pop("text", None)
        if extra:
            payload.update(extra)
        with path.open("rb") as handle:
            return await self._client.call_multipart(
                method, payload, {field: (path.name, handle, None)}
            )

    @staticmethod
    def _message_payload(
        chat_id: int,
        text: str | None,
        reply_to_message_id: int | None,
        message_thread_id: int | None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"chat_id": chat_id}
        if text is not None:
            payload["text"] = text
        if reply_to_message_id is not None:
            payload["reply_parameters"] = {
                "message_id": reply_to_message_id,
                "allow_sending_without_reply": True,
            }
        if message_thread_id is not None:
            payload["message_thread_id"] = message_thread_id
        return payload


class _open_files:
    def __init__(self, paths: Sequence[Path]) -> None:
        self._paths = paths
        self._handles: list[Any] = []

    def __enter__(self) -> list[Any]:
        self._handles = [path.open("rb") for path in self._paths]
        return self._handles

    def __exit__(self, *_: object) -> None:
        for handle in self._handles:
            handle.close()
