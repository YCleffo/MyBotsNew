from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class _Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )


class RuntimeSettings(_Settings):
    model_config = SettingsConfigDict(env_prefix="APP_", env_file=".env", extra="ignore")

    env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    run_forever: bool = True


class PostgresSettings(_Settings):
    model_config = SettingsConfigDict(env_prefix="POSTGRES_", env_file=".env", extra="ignore")

    db: str = "mybots"
    user: str = "mybots_app"
    password: SecretStr = SecretStr("mybots_dev_change_me")
    host: str = "postgres"
    port: int = Field(default=5432, ge=1, le=65535)

    @property
    def sqlalchemy_url(self) -> str:
        from urllib.parse import quote_plus

        password = quote_plus(self.password.get_secret_value())
        return f"postgresql+asyncpg://{self.user}:{password}@{self.host}:{self.port}/{self.db}"


class TelegramSettings(_Settings):
    model_config = SettingsConfigDict(env_prefix="TELEGRAM_", env_file=".env", extra="ignore")

    bot_token: SecretStr | None = None
    bot_api_base_url: str = "http://host.docker.internal:8081"
    bot_api_local_mode: bool = True
    poll_timeout_seconds: int = Field(default=50, ge=1, le=600)
    request_timeout_seconds: int = Field(default=120, ge=1, le=3600)


class MediaSettings(_Settings):
    model_config = SettingsConfigDict(env_prefix="MEDIA_", env_file=".env", extra="ignore")

    root: Path = Path("/data/media")
    temp_root: Path = Path("/data/tmp")
    ffmpeg_bin: str = "ffmpeg"
    ffprobe_bin: str = "ffprobe"
    require_gpu: bool = False
    preferred_video_backend: Literal["auto", "nvenc", "cpu"] = "auto"


class JobsSettings(_Settings):
    model_config = SettingsConfigDict(env_prefix="JOBS_", env_file=".env", extra="ignore")

    worker_id: str = "mybots-local"
    poll_interval_seconds: float = Field(default=0.5, gt=0, le=60)
    lease_seconds: int = Field(default=90, ge=10, le=3600)
    heartbeat_seconds: int = Field(default=20, ge=1, le=600)
    max_concurrency: int = Field(default=4, ge=1, le=128)
    per_user_concurrency: int = Field(default=2, ge=1, le=32)


class DownloadsSettings(_Settings):
    model_config = SettingsConfigDict(env_prefix="DOWNLOADS_", env_file=".env", extra="ignore")

    max_items_per_request: int = Field(default=10, ge=1, le=100)


class AppSettings:
    def __init__(self) -> None:
        self.runtime = RuntimeSettings()
        self.postgres = PostgresSettings()
        self.telegram = TelegramSettings()
        self.media = MediaSettings()
        self.jobs = JobsSettings()
        self.downloads = DownloadsSettings()


@lru_cache(maxsize=1)
def load_settings() -> AppSettings:
    return AppSettings()
