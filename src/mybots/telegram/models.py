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
class TelegramCallbackQuery:
    id: str
    from_user: TelegramUser
    message: TelegramMessage | None
    data: str | None = None
    chat_instance: str | None = None
    raw: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class TelegramUpdate:
    update_id: int
    message: TelegramMessage | None
    raw: dict[str, Any]
    callback_query: TelegramCallbackQuery | None = None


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


def _message_text(message: dict[str, Any]) -> str | None:
    """Expand hidden HTTP links at Telegram's UTF-16 offsets, preserving link order."""
    field = "text" if isinstance(message.get("text"), str) else "caption"
    text = message.get(field)
    if not isinstance(text, str):
        return None
    entities = message.get("entities" if field == "text" else "caption_entities")
    if not isinstance(entities, list):
        return text
    encoded = text.encode("utf-16-le")
    parts: list[str] = []
    cursor = 0
    for raw in cast(list[object], entities):
        if not isinstance(raw, dict):
            continue
        entity = cast(dict[str, object], raw)
        url = entity.get("url")
        offset, length = entity.get("offset"), entity.get("length")
        if (
            entity.get("type") != "text_link"
            or not isinstance(url, str)
            or not url.lower().startswith(("https://", "http://"))
            or type(offset) is not int
            or type(length) is not int
            or not cursor <= offset * 2 < (offset + length) * 2 <= len(encoded)
        ):
            continue
        parts.append(encoded[cursor : offset * 2].decode("utf-16-le", errors="replace"))
        parts.append(f" {url} ")
        cursor = (offset + length) * 2
    if not parts:
        return text
    parts.append(encoded[cursor:].decode("utf-16-le", errors="replace"))
    return "".join(parts).strip()


def parse_message(parsed_message: dict[str, Any]) -> TelegramMessage | None:
    if not isinstance(parsed_message.get("chat"), dict):
        return None
    chat_data = cast(dict[str, Any], parsed_message["chat"])
    sender = parsed_message.get("from")
    return TelegramMessage(
        message_id=int(parsed_message["message_id"]),
        chat=parse_chat(chat_data),
        from_user=parse_user(cast(dict[str, Any], sender)) if isinstance(sender, dict) else None,
        text=_message_text(parsed_message),
        message_thread_id=parsed_message["message_thread_id"]
        if isinstance(parsed_message.get("message_thread_id"), int)
        else None,
        raw=parsed_message,
    )


def parse_update(data: dict[str, Any]) -> TelegramUpdate:
    update_id = int(data["update_id"])
    message_data = data.get("message")
    message: TelegramMessage | None = None
    if isinstance(message_data, dict):
        message = parse_message(cast(dict[str, Any], message_data))

    callback_data = data.get("callback_query")
    callback_query: TelegramCallbackQuery | None = None
    if isinstance(callback_data, dict):
        cb_dict = cast(dict[str, Any], callback_data)
        cb_user_data = cb_dict.get("from")
        if isinstance(cb_user_data, dict) and "id" in cb_dict:
            cb_user = parse_user(cast(dict[str, Any], cb_user_data))
            cb_msg = (
                parse_message(cast(dict[str, Any], cb_dict["message"]))
                if isinstance(cb_dict.get("message"), dict)
                else None
            )
            data_val = cb_dict.get("data")
            chat_inst_val = cb_dict.get("chat_instance")
            callback_query = TelegramCallbackQuery(
                id=str(cb_dict["id"]),
                from_user=cb_user,
                message=cb_msg,
                data=data_val if isinstance(data_val, str) else None,
                chat_instance=chat_inst_val if isinstance(chat_inst_val, str) else None,
                raw=cb_dict,
            )

    return TelegramUpdate(
        update_id=update_id,
        message=message,
        raw=data,
        callback_query=callback_query,
    )
