from pathlib import Path

import pytest

from mybots.config import AppSettings, TelegramSettings


def test_empty_telegram_environment_overrides_dotenv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "TELEGRAM_BOT_TOKEN=fixture-token\nTELEGRAM_OWNER_ID=12345\n", encoding="utf-8"
    )
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("TELEGRAM_OWNER_ID", "")
    settings = TelegramSettings()
    assert settings.bot_token is None
    assert settings.owner_id is None


def test_default_settings_are_constructible(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.delenv("POSTGRES_PORT", raising=False)
    monkeypatch.delenv("POSTGRES_HOST", raising=False)
    settings = AppSettings()
    assert settings.postgres.port == 5432
    assert settings.telegram.bot_api_local_mode is True
    assert settings.media.preferred_video_backend == "auto"
