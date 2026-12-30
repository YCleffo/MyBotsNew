"""Unit tests for Telegram Mini App / WebApp initData cryptographic validation."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.parse

import pytest

from mybots.auth.errors import (
    ExpiredInitDataError,
    FutureInitDataError,
    InvalidInitDataError,
)
from mybots.auth.telegram_webapp import validate_telegram_webapp_init_data

TEST_BOT_TOKEN = "123456789:ABCdefGHIjklMNOpqrSTUvwxYZ_test_token"


def create_signed_init_data(
    bot_token: str = TEST_BOT_TOKEN,
    user_dict: dict[str, str | int | bool] | None = None,
    auth_date: int | None = None,
    tamper_sig: bool = False,
    extra_params: dict[str, str] | None = None,
) -> str:
    if user_dict is None:
        user_dict = {
            "id": 987654321,
            "first_name": "Test",
            "last_name": "User",
            "username": "testuser",
            "language_code": "en",
        }
    if auth_date is None:
        auth_date = int(time.time())

    params: dict[str, str] = {
        "auth_date": str(auth_date),
        "user": json.dumps(user_dict, separators=(",", ":")),
    }
    if extra_params:
        params.update(extra_params)

    # Sort alphabetically by key
    sorted_pairs = sorted(params.items(), key=lambda x: x[0])
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted_pairs)

    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if tamper_sig:
        sig = "0" * 64

    params["hash"] = sig
    return urllib.parse.urlencode(params)


def test_valid_init_data_verification():
    now_ts = int(time.time())
    user_dict = {
        "id": 12345678,
        "first_name": "Alice",
        "last_name": "Smith",
        "username": "alicesmith",
        "language_code": "ru",
        "is_premium": True,
    }
    raw = create_signed_init_data(
        user_dict=user_dict,
        auth_date=now_ts,
        extra_params={"query_id": "AAHdF6IQAAAAAN0XohD_test", "start_param": "ref123"},
    )

    validated = validate_telegram_webapp_init_data(raw, TEST_BOT_TOKEN)
    assert validated.user.id == 12345678
    assert validated.user.first_name == "Alice"
    assert validated.user.last_name == "Smith"
    assert validated.user.username == "alicesmith"
    assert validated.user.language_code == "ru"
    assert validated.user.is_premium is True
    assert validated.query_id == "AAHdF6IQAAAAAN0XohD_test"
    assert validated.start_param == "ref123"
    fields = sorted(urllib.parse.parse_qsl(raw))
    signed = "\n".join(f"{k}={v}" for k, v in fields if k != "hash")
    assert validated.init_data_hash == hashlib.sha256(signed.encode("utf-8")).hexdigest()
    reordered = "&".join(reversed(raw.split("&")))
    second = validate_telegram_webapp_init_data(reordered, TEST_BOT_TOKEN)
    assert second.init_data_hash == validated.init_data_hash


def test_signature_tampering_rejected():
    raw = create_signed_init_data(tamper_sig=True)
    with pytest.raises(InvalidInitDataError, match="signature mismatch"):
        validate_telegram_webapp_init_data(raw, TEST_BOT_TOKEN)


def test_payload_tampering_rejected():
    # Sign valid payload, then modify user ID in URL
    raw = create_signed_init_data()
    tampered = raw.replace("987654321", "999999999")
    with pytest.raises(InvalidInitDataError, match="signature mismatch"):
        validate_telegram_webapp_init_data(tampered, TEST_BOT_TOKEN)


def test_missing_hash_rejected():
    raw = "auth_date=1710000000&user=%7B%22id%22%3A1%7D"
    with pytest.raises(InvalidInitDataError, match="Missing 'hash'"):
        validate_telegram_webapp_init_data(raw, TEST_BOT_TOKEN)


def test_empty_init_data_rejected():
    with pytest.raises(InvalidInitDataError, match="Empty or blank"):
        validate_telegram_webapp_init_data("", TEST_BOT_TOKEN)
    with pytest.raises(InvalidInitDataError, match="Empty or blank"):
        validate_telegram_webapp_init_data("   ", TEST_BOT_TOKEN)


def test_expired_auth_date_rejected():
    past_ts = int(time.time()) - 90000  # 25 hours ago (> 24h)
    raw = create_signed_init_data(auth_date=past_ts)
    with pytest.raises(ExpiredInitDataError, match="has expired"):
        validate_telegram_webapp_init_data(raw, TEST_BOT_TOKEN, max_age_seconds=86400)


def test_future_auth_date_rejected():
    future_ts = int(time.time()) + 120  # 2 minutes in future (> 30s)
    raw = create_signed_init_data(auth_date=future_ts)
    with pytest.raises(FutureInitDataError, match="in the future"):
        validate_telegram_webapp_init_data(raw, TEST_BOT_TOKEN, future_skew_seconds=30)


def test_bot_user_rejected():
    bot_user = {
        "id": 11223344,
        "first_name": "SpamBot",
        "is_bot": True,
    }
    raw = create_signed_init_data(user_dict=bot_user)
    with pytest.raises(InvalidInitDataError, match="Bot accounts cannot authenticate"):
        validate_telegram_webapp_init_data(raw, TEST_BOT_TOKEN)


def test_wrong_bot_token_rejected():
    raw = create_signed_init_data(bot_token=TEST_BOT_TOKEN)
    with pytest.raises(InvalidInitDataError, match="signature mismatch"):
        validate_telegram_webapp_init_data(raw, "wrong_bot_token_55555:XYZ")
