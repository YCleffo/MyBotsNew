"""One process, identity provider, source catalogue, filesystem and job queue."""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.access.provisioning import UserProvisioningService
from mybots.access.service import AccessService
from mybots.auth.sessions import TelegramWebAppAuthService
from mybots.db.repositories.access import AccessRepositoryImpl
from mybots.db.repositories.auth import AuthRepositoryImpl
from mybots.media.helper import PcCoordinator
from mybots.media.video import VideoEngine
from mybots.sources.access.pool import CookieProfileRegistry
from mybots.storage.http import SafeHttpClient
from mybots.storage.service import StorageService
from mybots.telegram.gateway import TelegramGateway
from mybots.workspace.requests import Operations
from mybots.workspace.shares import Shares


@dataclass(slots=True)
class Workspace:
    ops: Operations
    sessions: async_sessionmaker[AsyncSession]
    gateway: TelegramGateway
    http: SafeHttpClient
    storage: StorageService
    profiles: CookieProfileRegistry
    bot: str = ""
    base: str = ""
    video: VideoEngine = field(default_factory=VideoEngine)
    pc: PcCoordinator | None = None
    auth: TelegramWebAppAuthService = field(init=False, repr=False)
    sharing: Shares = field(init=False, repr=False)
    secret: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        settings = self.ops.settings
        cfg = settings.webapp
        token = settings.telegram.bot_token
        if not token:
            raise ValueError("Missing Telegram token")
        roles = AccessRepositoryImpl()
        self.auth = TelegramWebAppAuthService(
            AuthRepositoryImpl(),
            self.ops.users,
            UserProvisioningService(self.ops.users, roles),
            AccessService(roles),
            token.get_secret_value(),
            cfg.session_ttl_seconds,
            cfg.init_data_max_age_seconds,
            cfg.init_data_future_skew_seconds,
        )
        if cfg.enabled and (not cfg.link_secret or len(cfg.link_secret.get_secret_value()) < 32):
            raise ValueError("WEBAPP_LINK_SECRET must contain at least 32 characters")
        self.secret = cfg.link_secret.get_secret_value() if cfg.link_secret else ""
        self.sharing = Shares(self.secret)
        self.base = (cfg.public_url or "").rstrip("/") if cfg.enabled else ""
