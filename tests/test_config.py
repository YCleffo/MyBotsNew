import pytest

from mybots.config import AppSettings


def test_default_settings_are_constructible(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.delenv("POSTGRES_PORT", raising=False)
    monkeypatch.delenv("POSTGRES_HOST", raising=False)
    settings = AppSettings()
    assert settings.postgres.port == 5432
    assert settings.telegram.bot_api_local_mode is True
    assert settings.media.preferred_video_backend == "auto"
