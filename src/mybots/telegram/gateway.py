"""Replaceable TelegramGateway built on the thin Bot API client."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import Any, cast

from mybots.telegram.client import TelegramBotApiClient
from mybots.telegram.commands import private_commands
from mybots.telegram.errors import TelegramApiError, TelegramTransportError
from mybots.telegram.models import TelegramUpdate, TelegramUser, parse_update, parse_user


class TelegramGateway:
    def __init__(self, client: TelegramBotApiClient, *, telegram_only: bool = False) -> None:
        self._client = client
        self._telegram_only = telegram_only

    async def close(self) -> None:
        await self._client.close()

    async def get_me(self) -> TelegramUser:
        result = await self._client.call("getMe")
        if not isinstance(result, dict):
            raise TelegramApiError(500, "Invalid getMe response payload")
        return parse_user(cast(dict[str, Any], result))

    async def sync_private_commands(self) -> None:
        scope = {"scope": {"type": "all_private_chats"}}
        result: object = await self._client.call("getMyCommands", scope)
        if not isinstance(result, list):
            raise TelegramApiError(500, "Invalid command list")
        current = cast(list[dict[str, str]], result)
        wanted = private_commands(current, telegram_only=self._telegram_only)
        if len(wanted) > 100:
            raise TelegramApiError(400, "Too many private commands")
        if current != wanted:
            await self._client.call("setMyCommands", {**scope, "commands": wanted})
        if self._telegram_only and await self.menu_url():
            await self._client.call(
                "setChatMenuButton", {"menu_button": json.dumps({"type": "commands"})}
            )

    async def get_updates(
        self, *, offset: int | None = None, poll_timeout: int = 50
    ) -> list[TelegramUpdate]:
        payload: dict[str, Any] = {
            "timeout": poll_timeout,
            "allowed_updates": ["message", "callback_query"],
        }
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
        parse_mode: str | None = "HTML",
        reply_markup: dict[str, Any] | None = None,
    ) -> Any:
        payload = self._message_payload(chat_id, text, reply_to_message_id, message_thread_id)
        if parse_mode:
            payload["parse_mode"] = parse_mode
            if 'Источник: <a href="' in text:
                payload["link_preview_options"] = {"is_disabled": True}
        if reply_markup:
            payload["reply_markup"] = json.dumps(reply_markup)
        return await self._client.call("sendMessage", payload)

    async def send_private_report(
        self, telegram_id: int, caption: str, filename: str, content: bytes
    ) -> Any:
        if telegram_id <= 0:
            raise ValueError("A private chat is required")
        if not filename:
            return await self.send_private_notice(telegram_id, caption)
        mime = "text/csv" if filename.endswith(".csv") else "text/plain"
        return await self._client.call_multipart(
            "sendDocument",
            {
                "chat_id": telegram_id,
                "caption": caption,
                "parse_mode": "HTML",
                "protect_content": True,
            },
            {"document": (filename, content, mime)},
        )

    async def send_private_notice(self, telegram_id: int, message: str) -> Any:
        if telegram_id <= 0:
            raise ValueError("A private chat is required")
        return await self._client.call(
            "sendMessage",
            {
                "chat_id": telegram_id,
                "text": message,
                "parse_mode": "HTML",
                "protect_content": True,
                "link_preview_options": json.dumps({"is_disabled": True}),
            },
        )

    async def menu_url(self) -> str | None:
        result = await self._client.call("getChatMenuButton")
        if isinstance(result, dict):
            button = cast(dict[str, object], result)
            app = button.get("web_app")
            if button.get("type") == "web_app" and isinstance(app, dict):
                url = cast(dict[str, object], app).get("url")
                return url if isinstance(url, str) else None
        return None

    async def set_menu_url(self, url: str) -> None:
        await self._client.call(
            "setChatMenuButton",
            {
                "menu_button": json.dumps(
                    {"type": "web_app", "text": "Открыть", "web_app": {"url": url}}
                )
            },
        )

    async def progress_message(
        self, chat_id: int, body: str, message_id: int | None, thread_id: int | None
    ) -> int:
        if message_id is not None:
            await self._client.call(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "text": body,
                },
            )
            return message_id
        payload = self._message_payload(chat_id, body, None, thread_id)
        payload["disable_notification"] = True
        result: object = await self._client.call("sendMessage", payload)
        if isinstance(result, dict):
            mid = cast(dict[str, object], result).get("message_id")
            if type(mid) is int and mid > 0:
                return mid
        raise TelegramTransportError("Missing progress message ID", outcome_unknown=True)

    async def send_chat_action(
        self, chat_id: int, action: str, *, message_thread_id: int | None = None
    ) -> Any:
        payload: dict[str, Any] = {"chat_id": chat_id, "action": action}
        if message_thread_id is not None:
            payload["message_thread_id"] = message_thread_id
        return await self._client.call("sendChatAction", payload)

    async def delete_message(self, chat_id: int, message_id: int) -> Any:
        return await self._client.call(
            "deleteMessage", {"chat_id": chat_id, "message_id": message_id}
        )

    async def answer_callback_query(self, callback_query_id: str, text: str | None = None) -> Any:
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text is not None:
            payload["text"] = text
        return await self._client.call("answerCallbackQuery", payload)

    async def edit_message_reply_markup(
        self, chat_id: int, message_id: int, reply_markup: dict[str, Any]
    ) -> Any:
        return await self._client.call(
            "editMessageReplyMarkup",
            {"chat_id": chat_id, "message_id": message_id, "reply_markup": reply_markup},
        )

    async def get_file(self, file_id: str) -> Any:
        return await self._client.call("getFile", {"file_id": file_id})

    async def posting_channel(self, target: int | str, user_id: int) -> tuple[int, str] | None:
        """Both the binding owner and the bot need posting rights, including on re-check."""
        info: dict[str, Any] = await self._client.call("getChat", {"chat_id": target})
        if info.get("type") != "channel" or type(info.get("id")) is not int:
            return None
        channel_id = int(info["id"])
        for actor in ((await self.get_me()).id, user_id):
            member: dict[str, Any] = await self._client.call(
                "getChatMember", {"chat_id": channel_id, "user_id": actor}
            )
            if member.get("status") != "creator" and not (
                member.get("status") == "administrator" and member.get("can_post_messages") is True
            ):
                return None
        return channel_id, str(info.get("title") or channel_id)

    async def copy_messages(
        self, channel_id: int, from_chat_id: int, ids: list[int]
    ) -> list[dict[str, Any]]:
        if not 1 <= len(ids) <= 100 or ids != sorted(set(ids)):
            raise ValueError("Expected 1 to 100 ordered, distinct message IDs")
        result: list[dict[str, Any]] = await self._client.call(
            "copyMessages",
            {
                "chat_id": channel_id,
                "from_chat_id": from_chat_id,
                "message_ids": ids,
                "disable_notification": True,
            },
        )
        return result

    async def download_file(self, file_path: str) -> AsyncIterator[bytes]:
        async for chunk in self._client.download_file(file_path):
            yield chunk

    async def send_photo(
        self,
        chat_id: int,
        path: Path,
        *,
        filename: str | None = None,
        caption: str | None = None,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
        parse_mode: str | None = "HTML",
        reply_markup: dict[str, Any] | None = None,
    ) -> Any:
        extra: dict[str, Any] = {}
        if parse_mode:
            extra["parse_mode"] = parse_mode
        if reply_markup:
            extra["reply_markup"] = json.dumps(reply_markup)
        return await self._send_file(
            "sendPhoto",
            "photo",
            chat_id,
            path,
            caption,
            reply_to_message_id,
            message_thread_id,
            extra,
            filename,
        )

    async def send_video(
        self,
        chat_id: int,
        path: Path,
        *,
        width: int | None = None,
        height: int | None = None,
        duration: int | None = None,
        filename: str | None = None,
        caption: str | None = None,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
        parse_mode: str | None = "HTML",
        reply_markup: dict[str, Any] | None = None,
    ) -> Any:
        extra: dict[str, Any] = {
            key: value
            for key, value in {"width": width, "height": height, "duration": duration}.items()
            if value is not None
        }
        if parse_mode:
            extra["parse_mode"] = parse_mode
        if reply_markup:
            extra["reply_markup"] = json.dumps(reply_markup)
        return await self._send_file(
            "sendVideo",
            "video",
            chat_id,
            path,
            caption,
            reply_to_message_id,
            message_thread_id,
            extra,
            filename,
        )

    async def send_audio(
        self,
        chat_id: int,
        path: Path,
        *,
        filename: str | None = None,
        caption: str | None = None,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
        duration: int | None = None,
        title: str | None = None,
        performer: str | None = None,
        parse_mode: str | None = "HTML",
        reply_markup: dict[str, Any] | None = None,
    ) -> Any:
        extra = {
            k: v
            for k, v in {"duration": duration, "title": title, "performer": performer}.items()
            if v is not None
        }
        if parse_mode:
            extra["parse_mode"] = parse_mode
        if reply_markup:
            extra["reply_markup"] = json.dumps(reply_markup)
        return await self._send_file(
            "sendAudio",
            "audio",
            chat_id,
            path,
            caption,
            reply_to_message_id,
            message_thread_id,
            extra,
            filename,
        )

    async def send_audio_by_file_id(
        self,
        chat_id: int,
        file_id: str,
        *,
        reply_to_message_id: int | None = None,
        caption: str | None = None,
        duration: int | None = None,
        title: str | None = None,
        performer: str | None = None,
    ) -> Any:
        payload = self._message_payload(chat_id, None, reply_to_message_id, None)
        payload.pop("text", None)
        payload["audio"] = file_id
        if duration is not None:
            payload["duration"] = duration
        if title:
            payload["title"] = title
        if performer:
            payload["performer"] = performer
        if caption:
            payload.update(caption=caption, parse_mode="HTML")
        return await self._client.call("sendAudio", payload)

    async def send_document(
        self,
        chat_id: int,
        path: Path,
        *,
        filename: str | None = None,
        caption: str | None = None,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
        parse_mode: str | None = "HTML",
        reply_markup: dict[str, Any] | None = None,
    ) -> Any:
        extra: dict[str, Any] = {"disable_content_type_detection": True}
        if parse_mode:
            extra["parse_mode"] = parse_mode
        if reply_markup:
            extra["reply_markup"] = json.dumps(reply_markup)
        return await self._send_file(
            "sendDocument",
            "document",
            chat_id,
            path,
            caption,
            reply_to_message_id,
            message_thread_id,
            extra,
            filename,
        )

    async def send_video_note(
        self,
        chat_id: int,
        path: Path,
        *,
        source_url: str | None = None,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
    ) -> Any:
        # Telegram video notes do not support captions.
        extra: dict[str, str] = {}
        if source_url:
            extra["reply_markup"] = json.dumps(
                {"inline_keyboard": [[{"text": "Источник", "url": source_url}]]}
            )
        return await self._send_file(
            "sendVideoNote",
            "video_note",
            chat_id,
            path,
            None,
            reply_to_message_id,
            message_thread_id,
            extra,
        )

    async def send_media_group(
        self,
        chat_id: int,
        media: Sequence[dict[str, Any]],
        paths: Sequence[Path],
        *,
        filenames: Sequence[str] | None = None,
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
        with ExitStack() as stack:
            files: dict[str, tuple[str, Any, str | None]] = {
                f"file{i}": (
                    filenames[i] if filenames else path.name,
                    stack.enter_context(path.open("rb")),
                    None,
                )
                for i, path in enumerate(paths)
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
        filename: str | None = None,
    ) -> Any:
        payload = self._message_payload(chat_id, None, reply_to_message_id, message_thread_id)
        if isinstance(payload.get("reply_parameters"), dict):
            payload["reply_parameters"] = json.dumps(payload["reply_parameters"])
        if caption is not None:
            payload["caption"] = caption
        if extra:
            payload.update(extra)
        with path.open("rb") as handle:
            return await self._client.call_multipart(
                method, payload, {field: (filename or path.name, handle, None)}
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
