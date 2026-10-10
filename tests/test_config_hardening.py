"""Tests for configuration hardening and cross-field validation rules."""

from __future__ import annotations

import pytest
from pydantic import SecretStr, ValidationError

from mybots.config import (
    AppSettings,
    JobsSettings,
    PostgresSettings,
    RuntimeSettings,
    TelegramSettings,
    WebAppSettings,
)


def test_jobs_lease_heartbeat_ratio():
    # Valid: heartbeat (20) <= lease (60) // 2 (30)
    jobs = JobsSettings.model_validate({"lease_seconds": 60, "heartbeat_seconds": 20})
    assert jobs.lease_seconds == 60

    # Invalid: heartbeat (40) > lease (60) // 2 (30)
    with pytest.raises(ValidationError, match=r"heartbeat_seconds.*lease_seconds"):
        JobsSettings.model_validate({"lease_seconds": 60, "heartbeat_seconds": 40})


def test_jobs_per_user_concurrency():
    # Valid: per_user (2) <= max (4)
    jobs = JobsSettings.model_validate({"max_concurrency": 4, "per_user_concurrency": 2})
    assert jobs.per_user_concurrency == 2

    # Invalid: per_user (5) > max (4)
    with pytest.raises(ValidationError, match=r"per_user_concurrency.*max_concurrency"):
        JobsSettings.model_validate({"max_concurrency": 4, "per_user_concurrency": 5})


def test_jobs_worker_id_max_length():
    # Valid
    jobs = JobsSettings.model_validate({"worker_id": "valid-worker-123"})
    assert jobs.worker_id == "valid-worker-123"

    # Too long (> 128 chars)
    with pytest.raises(ValidationError):
        JobsSettings.model_validate({"worker_id": "a" * 129})


def test_telegram_base_url_no_userinfo():
    # Valid
    tg = TelegramSettings(bot_api_base_url="https://api.telegram.org")
    assert tg.bot_api_base_url == "https://api.telegram.org"

    # Invalid: includes userinfo
    with pytest.raises(ValidationError, match="userinfo"):
        TelegramSettings(bot_api_base_url="https://user:pass@api.telegram.org")


def test_production_rejects_default_postgres_password():
    with pytest.raises(ValueError, match="Default development PostgreSQL password"):
        AppSettings(
            runtime=RuntimeSettings(env="production"),
            postgres=PostgresSettings(password=SecretStr("mybots_dev_change_me")),
        )


def test_webapp_settings_defaults():
    settings = WebAppSettings()
    assert settings.session_ttl_seconds == 86400
    assert settings.init_data_max_age_seconds == 86400
    assert settings.init_data_future_skew_seconds == 30
    assert settings.secure_cookies is True
    assert settings.cookie_samesite == "lax"
