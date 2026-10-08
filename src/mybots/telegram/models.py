"""Small immutable DTOs parsed from Telegram Bot API responses."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast


@dataclass(frozen=True, slots=True)
class TelegramUser:
    id: int
    is_bot: bool
    first_name: str
    username: str | None = None
    last_name: str | None = None
    language_code: str | None = None


@dataclass(frozen=True, slots=True)
class TelegramChat:
    id: int
    type: str
    title: str | None = None
    username: str | None = None


@dataclass(frozen=True, slots=True)
class TelegramMessage:
    message_id: int
    chat: TelegramChat
    from_user: TelegramUser | None
    text: str | None = None
    message_thread_id: int | None = None
    raw: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class TelegramUpdate:
    update_id: int
    message: TelegramMessage | None
    raw: dict[str, Any]


def parse_user(data: dict[str, Any]) -> TelegramUser:
    return TelegramUser(
        id=int(data["id"]),
        is_bot=bool(data.get("is_bot", False)),
        first_name=str(data.get("first_name", "")),
        username=data.get("username"),
        last_name=data.get("last_name"),
        language_code=data.get("language_code"),
    )


def parse_chat(data: dict[str, Any]) -> TelegramChat:
    return TelegramChat(
        id=int(data["id"]),
        type=str(data.get("type", "private")),
        title=data.get("title"),
        username=data.get("username"),
    )


def parse_update(data: dict[str, Any]) -> TelegramUpdate:
    message_data = data.get("message")
    message: TelegramMessage | None = None
    if isinstance(message_data, dict):
        parsed_message = cast(dict[str, Any], message_data)
        if not isinstance(parsed_message.get("chat"), dict):
            return TelegramUpdate(update_id=int(data["update_id"]), message=None, raw=data)
        chat_data = cast(dict[str, Any], parsed_message["chat"])
        sender = parsed_message.get("from")
        message = TelegramMessage(
            message_id=int(parsed_message["message_id"]),
            chat=parse_chat(chat_data),
            from_user=parse_user(cast(dict[str, Any], sender))
            if isinstance(sender, dict)
            else None,
            text=parsed_message["text"]
            if isinstance(parsed_message.get("text"), str)
            else None,
            message_thread_id=parsed_message["message_thread_id"]
            if isinstance(parsed_message.get("message_thread_id"), int)
            else None,
            raw=parsed_message,
        )
    return TelegramUpdate(
        update_id=int(data["update_id"]), message=message, raw=data
    )
