"""Strict, framework-independent Telegram Mini App / WebApp initData validation.

Implements official Telegram Bot API validation specification:
https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app
"""

from __future__ import annotations

import hashlib
import hmac
import json
import urllib.parse
from datetime import UTC, datetime
from typing import cast

import structlog

from mybots.auth.errors import (
    ExpiredInitDataError,
    FutureInitDataError,
    InvalidInitDataError,
)
from mybots.auth.models import (
    TelegramWebAppInitData,
    TelegramWebAppUser,
)

log = structlog.get_logger(__name__)


def validate_telegram_webapp_init_data(
    raw_init_data: str,
    bot_token: str,
    max_age_seconds: int = 86400,
    future_skew_seconds: int = 30,
) -> TelegramWebAppInitData:
    """Validate and parse Telegram WebApp raw initData string.

    Args:
        raw_init_data: The raw query string received from Telegram.WebApp.initData.
        bot_token: The Telegram bot token used to sign the data.
        max_age_seconds: Maximum allowed age of auth_date in seconds (default 24h).
        future_skew_seconds: Maximum allowed clock drift in seconds (default 30s).

    Returns:
        Validated TelegramWebAppInitData instance.

    Raises:
        InvalidInitDataError: If signature, format, or hash is invalid.
        ExpiredInitDataError: If auth_date is older than max_age_seconds.
        FutureInitDataError: If auth_date is in the future beyond future_skew_seconds.
    """
    if not bot_token:
        raise ValueError("bot_token must not be empty.")
    if not raw_init_data or not raw_init_data.strip():
        raise InvalidInitDataError("Empty or blank initData.")

    # 1. Parse query string preserving raw parameters
    try:
        parsed_pairs = urllib.parse.parse_qsl(
            raw_init_data,
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=32,
            errors="strict",
        )
    except Exception as exc:
        raise InvalidInitDataError(f"Malformed query string: {exc}") from exc

    if not parsed_pairs:
        raise InvalidInitDataError("No parameters found in initData.")

    param_dict: dict[str, str] = dict(parsed_pairs)

    if len(param_dict) != len(parsed_pairs) or any(
        not k.isidentifier() or not k.isascii() or "\n" in v or "\r" in v for k, v in parsed_pairs
    ):
        raise InvalidInitDataError("Malformed or duplicated initData fields.")

    # 2. Extract and remove hash
    received_hash = param_dict.get("hash")
    if not received_hash or not received_hash.isascii() or len(received_hash) != 64:
        raise InvalidInitDataError("Missing 'hash' parameter in initData.")

    # 3. Build data_check_string from sorted pairs (excluding 'hash')
    check_pairs = [(k, v) for k, v in parsed_pairs if k != "hash"]
    # Group by key in sorted order
    sorted_pairs = sorted(check_pairs, key=lambda x: x[0])
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted_pairs)

    # 4. Compute secret key: HMAC_SHA256(b"WebAppData", bot_token)
    secret_key = hmac.new(
        key=b"WebAppData",
        msg=bot_token.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).digest()

    # 5. Compute signature: HMAC_SHA256(secret_key, data_check_string)
    calculated_hash = hmac.new(
        key=secret_key,
        msg=data_check_string.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).hexdigest()

    # 6. Constant-time signature comparison
    if not hmac.compare_digest(calculated_hash.lower(), received_hash.lower()):
        log.warning("webapp_init_data_signature_mismatch")
        raise InvalidInitDataError("Telegram WebApp initData HMAC-SHA256 signature mismatch.")

    # 7. Validate auth_date timestamp
    auth_date_raw = param_dict.get("auth_date")
    if not auth_date_raw:
        raise InvalidInitDataError("Missing 'auth_date' parameter in initData.")

    try:
        auth_timestamp = int(auth_date_raw)
    except ValueError as exc:
        raise InvalidInitDataError(f"Invalid integer auth_date: {auth_date_raw!r}") from exc

    if not 0 < auth_timestamp < 253402300800:
        raise InvalidInitDataError("Invalid Telegram timestamp.")
    auth_dt = datetime.fromtimestamp(auth_timestamp, tz=UTC)
    now = datetime.now(tz=UTC)
    age_seconds = (now - auth_dt).total_seconds()

    if age_seconds < -future_skew_seconds:
        raise FutureInitDataError(skew_seconds=-age_seconds, max_skew_seconds=future_skew_seconds)

    if age_seconds > max_age_seconds:
        raise ExpiredInitDataError(auth_age_seconds=age_seconds, max_age_seconds=max_age_seconds)

    # 8. Parse and validate user object
    user_json = param_dict.get("user")
    if not user_json:
        raise InvalidInitDataError("Missing 'user' parameter in initData.")

    try:
        user_raw: object = json.loads(user_json)
    except Exception as exc:
        raise InvalidInitDataError(f"Malformed JSON in 'user' parameter: {exc}") from exc

    if not isinstance(user_raw, dict):
        raise InvalidInitDataError("User object missing required 'id' or 'first_name' field.")

    raw_dict = cast(dict[str, object], user_raw)
    if "id" not in raw_dict or "first_name" not in raw_dict:
        raise InvalidInitDataError("User object missing required 'id' or 'first_name' field.")

    if raw_dict.get("is_bot") is True:
        raise InvalidInitDataError("Bot accounts cannot authenticate via Telegram Mini App.")

    raw_id = raw_dict["id"]
    try:
        telegram_user_id = int(str(raw_id))
    except (ValueError, TypeError) as exc:
        raise InvalidInitDataError(f"Invalid user ID in initData: {raw_id!r}") from exc

    if not 0 < telegram_user_id < 2**52:
        raise InvalidInitDataError("Invalid Telegram user ID.")
    webapp_user = TelegramWebAppUser(
        id=telegram_user_id,
        first_name=str(raw_dict["first_name"]),
        last_name=str(raw_dict["last_name"]) if raw_dict.get("last_name") is not None else None,
        username=str(raw_dict["username"]) if raw_dict.get("username") is not None else None,
        language_code=str(raw_dict["language_code"])
        if raw_dict.get("language_code") is not None
        else None,
        is_premium=bool(raw_dict["is_premium"]) if "is_premium" in raw_dict else None,
        allows_write_to_pm=bool(raw_dict["allows_write_to_pm"])
        if "allows_write_to_pm" in raw_dict
        else None,
        photo_url=str(raw_dict["photo_url"]) if raw_dict.get("photo_url") is not None else None,
    )

    # 9. Compute stable SHA-256 hash of the signed fields for replay detection
    init_data_hash = hashlib.sha256(data_check_string.encode("utf-8")).hexdigest()

    # Optional fields
    can_send_after_val: int | None = None
    if "can_send_after" in param_dict:
        try:
            can_send_after_val = int(param_dict["can_send_after"])
        except ValueError:
            pass

    log.info(
        "webapp_init_data_validated",
        telegram_user_id=webapp_user.id,
        auth_date=auth_dt.isoformat(),
    )

    return TelegramWebAppInitData(
        raw_init_data=raw_init_data,
        init_data_hash=init_data_hash,
        auth_date=auth_dt,
        hash=received_hash,
        user=webapp_user,
        query_id=param_dict.get("query_id"),
        chat_type=param_dict.get("chat_type"),
        chat_instance=param_dict.get("chat_instance"),
        start_param=param_dict.get("start_param"),
        can_send_after=can_send_after_val,
    )
