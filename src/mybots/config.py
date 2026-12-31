from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator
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
    journal_dir: Path | None = None
    journal_backups: int = Field(default=14, ge=1, le=365)
    run_forever: bool = True
    telegram_only: bool = False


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
    owner_id: int | None = Field(default=None, gt=0, lt=2**52)
    bot_api_base_url: str = "http://host.docker.internal:8081"
    bot_api_local_mode: bool = True
    poll_timeout_seconds: int = Field(default=50, ge=1, le=600)
    request_timeout_seconds: int = Field(default=120, ge=1, le=3600)
    max_upload_bytes: int = Field(default=2_000_000_000, ge=1024)

    @field_validator("bot_token", "owner_id", mode="before")
    @classmethod
    def empty_telegram_identity(cls, value: object) -> object:
        # An explicit empty override must disable an identity even if .env defines it.
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def validate_bot_api_url(self) -> TelegramSettings:
        parts = urlsplit(self.bot_api_base_url)
        if parts.scheme not in ("http", "https"):
            raise ValueError(
                f"TELEGRAM_BOT_API_BASE_URL must use http or https scheme, got {parts.scheme!r}"
            )
        if parts.username or parts.password:
            raise ValueError("TELEGRAM_BOT_API_BASE_URL must not contain userinfo/credentials")
        if not parts.netloc:
            raise ValueError("TELEGRAM_BOT_API_BASE_URL must have a valid host")
        return self


class MediaSettings(_Settings):
    model_config = SettingsConfigDict(env_prefix="MEDIA_", env_file=".env", extra="ignore")

    root: Path = Path("/data/media")
    temp_root: Path = Path("/data/tmp")
    ffmpeg_bin: str = "ffmpeg"
    ffprobe_bin: str = "ffprobe"
    require_gpu: bool = False
    preferred_video_backend: Literal["auto", "nvenc", "cpu"] = "auto"
    helper_token: SecretStr | None = Field(default=None, min_length=32)


class JobsSettings(_Settings):
    model_config = SettingsConfigDict(env_prefix="JOBS_", env_file=".env", extra="ignore")

    worker_id: str = Field(default="mybots-local", max_length=128)
    poll_interval_seconds: float = Field(default=0.5, gt=0, le=60)
    lease_seconds: int = Field(default=90, ge=10, le=3600)
    heartbeat_seconds: int = Field(default=20, ge=1, le=600)
    max_concurrency: int = Field(default=4, ge=1, le=128)
    per_user_concurrency: int = Field(default=2, ge=1, le=32)
    telegram_concurrency: int = Field(default=5, ge=1, le=64)
    network_concurrency: int = Field(default=4, ge=1, le=64)
    resolve_concurrency: int = Field(default=2, ge=1, le=16)
    command_concurrency: int = Field(default=2, ge=1, le=8)
    adaptive_concurrency: bool = True
    io_concurrency: int = Field(default=4, ge=1, le=64)
    cpu_concurrency: int = Field(default=2, ge=1, le=32)
    gpu_concurrency: int = Field(default=1, ge=1, le=16)

    @model_validator(mode="after")
    def validate_concurrency_and_lease(self) -> JobsSettings:
        if self.heartbeat_seconds >= self.lease_seconds:
            raise ValueError(
                f"heartbeat_seconds ({self.heartbeat_seconds}) must be strictly less than lease_seconds ({self.lease_seconds})"
            )
        if self.heartbeat_seconds > (self.lease_seconds // 2):
            raise ValueError(
                f"heartbeat_seconds ({self.heartbeat_seconds}) must not exceed half of lease_seconds ({self.lease_seconds})"
            )
        if self.per_user_concurrency > self.max_concurrency:
            raise ValueError(
                f"per_user_concurrency ({self.per_user_concurrency}) cannot exceed max_concurrency ({self.max_concurrency})"
            )
        return self


class DownloadsSettings(_Settings):
    model_config = SettingsConfigDict(env_prefix="DOWNLOADS_", env_file=".env", extra="ignore")

    max_items_per_request: int = Field(default=40, ge=1, le=100)
    max_raw_input_length: int = Field(default=4096, ge=1, le=65536)
    max_url_length: int = Field(default=2048, ge=1, le=8192)
    generic_web_max_resolved_items: int = Field(default=50, ge=1, le=1000)
    generic_web_max_html_bytes: int = Field(default=2 * 1024 * 1024, ge=1024)
    generic_web_max_asset_bytes: int = Field(default=1_900_000_000, ge=1024)
    generic_web_max_total_bytes_per_item: int = Field(default=2_000_000_000, ge=1024)


class YoutubeSettings(_Settings):
    model_config = SettingsConfigDict(env_prefix="YOUTUBE_", env_file=".env", extra="ignore")

    enabled: bool = True
    metadata_timeout_seconds: int = Field(default=60, ge=5, le=600)
    download_timeout_seconds: int = Field(default=3600, ge=30, le=14400)
    max_asset_bytes: int = Field(default=1_900_000_000, ge=1024, le=10_000_000_000)
    max_total_bytes_per_item: int = Field(default=2_000_000_000, ge=1024, le=20_000_000_000)
    max_playlist_items: int = Field(default=50, ge=1, le=500)
    js_runtime: Literal["node", "deno"] = "node"

    @model_validator(mode="after")
    def validate_limits(self) -> YoutubeSettings:
        if self.max_total_bytes_per_item < self.max_asset_bytes:
            raise ValueError("YOUTUBE_MAX_TOTAL_BYTES_PER_ITEM must cover one asset")
        return self


class WebAppSettings(_Settings):
    model_config = SettingsConfigDict(
        env_prefix="WEBAPP_", env_file=".env", env_ignore_empty=True, extra="ignore"
    )

    enabled: bool = False
    quick_tunnel: bool = False
    link_secret: SecretStr | None = None
    port: int = Field(default=8088, ge=1024, le=65535)
    upload_max_bytes: int = Field(default=1_900_000_000, ge=1_048_576, le=2_000_000_000)
    user_quota_bytes: int = Field(default=20_000_000_000, ge=1_048_576)
    max_open_requests: int = Field(default=10, ge=1, le=100)
    public_url: str | None = None
    public_origin: str | None = None
    init_data_max_age_seconds: int = Field(default=86400, gt=0)
    init_data_future_skew_seconds: int = Field(default=30, ge=0)
    session_ttl_seconds: int = Field(default=86400, gt=0)
    cookie_name: str = "mybots_session"
    secure_cookies: bool = True
    cookie_samesite: str = "lax"
    init_data_max_bytes: int = Field(default=4096, ge=128, le=65536)

    @model_validator(mode="after")
    def validate_urls_and_origins(self) -> WebAppSettings:
        if self.quick_tunnel and (self.public_origin or self.public_url):
            raise ValueError("Choose a fixed HTTPS address or a managed tunnel")
        if self.public_url:
            parts = urlsplit(self.public_url)
            if parts.scheme not in ("http", "https"):
                raise ValueError(
                    f"WEBAPP_PUBLIC_URL must use http or https scheme, got {parts.scheme!r}"
                )
            if parts.username or parts.password:
                raise ValueError("WEBAPP_PUBLIC_URL must not contain user credentials")

        if self.public_origin:
            if self.public_origin == "*":
                raise ValueError("WEBAPP_PUBLIC_ORIGIN cannot be wildcard '*'")
            orig_parts = urlsplit(self.public_origin)
            if orig_parts.scheme not in ("http", "https"):
                raise ValueError(
                    f"WEBAPP_PUBLIC_ORIGIN must use http or https scheme, got {orig_parts.scheme!r}"
                )
            if orig_parts.username or orig_parts.password:
                raise ValueError("WEBAPP_PUBLIC_ORIGIN must not contain user credentials")
            if orig_parts.path and orig_parts.path != "":
                raise ValueError("WEBAPP_PUBLIC_ORIGIN must be origin only (no path)")

            if self.public_url:
                url_parts = urlsplit(self.public_url)
                expected_origin = f"{url_parts.scheme}://{url_parts.netloc}"
                if self.public_origin.rstrip("/") != expected_origin.rstrip("/"):
                    raise ValueError(
                        f"WEBAPP_PUBLIC_ORIGIN ({self.public_origin!r}) does not match origin of WEBAPP_PUBLIC_URL ({expected_origin!r})"
                    )

        return self


class SourceAuthSettings(_Settings):
    model_config = SettingsConfigDict(env_prefix="SOURCE_AUTH_", env_file=".env", extra="ignore")

    cookie_root: Path = Path("runtime/cookies")
    instagram_allowed_user_ids: frozenset[UUID] = frozenset()
    youtube_allowed_user_ids: frozenset[UUID] = frozenset()
    rescan_seconds: int = Field(default=30, ge=1, le=3600)
    max_profiles_per_source: int = Field(default=50, ge=1, le=500)
    max_cookie_file_bytes: int = Field(default=256 * 1024, ge=128, le=10 * 1024 * 1024)
    profile_max_concurrency: int = Field(default=1, ge=1, le=16)
    default_cooldown_seconds: int = Field(default=300, ge=5, le=86400)
    max_cooldown_seconds: int = Field(default=3600, ge=60, le=604800)
    profile_lease_seconds: int = Field(default=60, ge=5, le=3600)


class YandexMusicSettings(_Settings):
    model_config = SettingsConfigDict(env_prefix="YANDEX_MUSIC_", env_file=".env", extra="ignore")

    oauth_token: SecretStr = SecretStr("")
    cookies_file: Path | None = None
    quality: Literal["lossless", "hq"] = "lossless"

    @field_validator("oauth_token", mode="before")
    @classmethod
    def strip_oauth_token(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("cookies_file", mode="before")
    @classmethod
    def empty_cookies_file(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value


class AppSettings:
    def __init__(
        self,
        runtime: RuntimeSettings | None = None,
        postgres: PostgresSettings | None = None,
        telegram: TelegramSettings | None = None,
        media: MediaSettings | None = None,
        jobs: JobsSettings | None = None,
        downloads: DownloadsSettings | None = None,
        youtube: YoutubeSettings | None = None,
        webapp: WebAppSettings | None = None,
        source_auth: SourceAuthSettings | None = None,
        yandex_music: YandexMusicSettings | None = None,
    ) -> None:
        self.runtime = runtime or RuntimeSettings()
        self.postgres = postgres or PostgresSettings()
        self.telegram = telegram or TelegramSettings()
        self.media = media or MediaSettings()
        self.jobs = jobs or JobsSettings()
        self.downloads = downloads or DownloadsSettings()
        self.youtube = youtube or YoutubeSettings()
        self.webapp = webapp or WebAppSettings()
        if self.runtime.telegram_only:
            self.webapp = self.webapp.model_copy(
                update={
                    "enabled": False,
                    "quick_tunnel": False,
                    "public_url": None,
                    "public_origin": None,
                }
            )
        self.source_auth = source_auth or SourceAuthSettings()
        self.yandex_music = yandex_music or YandexMusicSettings()

        self._validate_cross_field_invariants()

    def _validate_cross_field_invariants(self) -> None:
        if self.runtime.env == "production":
            if self.postgres.password.get_secret_value() == "mybots_dev_change_me":
                raise ValueError(
                    "Default development PostgreSQL password cannot be used in production."
                )
            if self.webapp.enabled and not self.webapp.quick_tunnel:
                if not self.webapp.public_url or not self.webapp.public_url.startswith("https://"):
                    raise ValueError(
                        "WEBAPP_PUBLIC_URL must be an HTTPS URL in production when WebApp is enabled."
                    )
                if not self.webapp.public_origin or not self.webapp.public_origin.startswith(
                    "https://"
                ):
                    raise ValueError(
                        "WEBAPP_PUBLIC_ORIGIN must be HTTPS in production when WebApp is enabled."
                    )


@lru_cache(maxsize=1)
def load_settings() -> AppSettings:
    return AppSettings()
