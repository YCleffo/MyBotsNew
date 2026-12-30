"""TelegramWebAppAuthService — coordinates WebApp initData validation, replay defense, and session lifecycle."""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.access.service import AccessService
from mybots.auth.errors import (
    InitDataReplayError,
    SessionExpiredError,
    SessionNotFoundError,
    SessionRevokedError,
    UserBlockedAuthError,
)
from mybots.auth.models import (
    AuthenticatedSession,
    WebAppSession,
)
from mybots.auth.repository import AuthRepository
from mybots.auth.telegram_webapp import validate_telegram_webapp_init_data
from mybots.core.errors import UserBlockedError, UserNotFoundError
from mybots.core.ids import new_id
from mybots.core.models import TelegramIdentityInput, User

if TYPE_CHECKING:
    from mybots.access.provisioning import UserProvisioningService
    from mybots.db.repositories.users import UserRepository

log = structlog.get_logger(__name__)


def _hash_token(raw_token: str) -> str:
    """Compute SHA-256 hex digest of an opaque bearer token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class TelegramWebAppAuthService:
    """Coordinates Telegram Mini App authentication, anti-replay, and session management."""

    def __init__(
        self,
        auth_repository: AuthRepository,
        user_repository: UserRepository,
        provisioning_service: UserProvisioningService,
        access_service: AccessService,
        bot_token: str,
        session_ttl_seconds: int = 86400,
        init_data_max_age_seconds: int = 86400,
        future_skew_seconds: int = 30,
    ) -> None:
        self._auth_repo = auth_repository
        self._user_repo = user_repository
        self._provisioning = provisioning_service
        self._access_service = access_service
        self._bot_token = bot_token
        self._session_ttl_seconds = session_ttl_seconds
        self._init_data_max_age_seconds = init_data_max_age_seconds
        self._future_skew_seconds = future_skew_seconds

    async def authenticate_init_data(
        self,
        session: AsyncSession,
        raw_init_data: str,
    ) -> AuthenticatedSession:
        """Validate initData, enforce replay safety, onboard/fetch user, and create session."""
        # 1. Validate signature, timestamp, and payload format
        validated = validate_telegram_webapp_init_data(
            raw_init_data=raw_init_data,
            bot_token=self._bot_token,
            max_age_seconds=self._init_data_max_age_seconds,
            future_skew_seconds=self._future_skew_seconds,
        )

        # 2. Anti-replay defense: check if this initData hash was already used for an active session
        existing_session = await self._auth_repo.get_session_by_init_data_hash(
            session, validated.init_data_hash
        )
        if existing_session is not None:
            log.warning(
                "webapp_init_data_replay_rejected",
                telegram_user_id=validated.user.id,
            )
            raise InitDataReplayError(
                f"initData with hash {validated.init_data_hash} has already been consumed."
            )

        # 3. Race-safe Telegram identity provisioning (or profile refresh)
        identity_input = TelegramIdentityInput(
            telegram_user_id=validated.user.id,
            first_name=validated.user.first_name,
            last_name=validated.user.last_name,
            username=validated.user.username,
            language_code=validated.user.language_code,
            is_bot=False,
        )
        (
            user,
            _identity,
            is_new_user,
        ) = await self._provisioning.get_or_create_from_telegram_identity(session, identity_input)

        # 4. Check if user is active / not blocked
        try:
            await self._access_service.get_access_context(session, user.id)
        except (UserBlockedError, UserNotFoundError) as exc:
            raise UserBlockedAuthError(f"User {user.id} is blocked or inactive.") from exc

        # Serialize competing launches, including multiple simultaneous first opens.
        if (
            await self._auth_repo.get_session_by_init_data_hash(session, validated.init_data_hash)
            is not None
        ):
            raise InitDataReplayError("Telegram launch has already been consumed.")
        return await self._issue(
            session, user, is_new_user, validated.init_data_hash, validated.auth_date
        )

    async def issue_for_browser(self, session: AsyncSession, user_id: UUID) -> AuthenticatedSession:
        """The caller has consumed a short-lived ticket issued in the owner's private chat."""
        user = await self._user_repo.get_by_id(session, user_id)
        if not user or not user.is_active:
            raise UserBlockedAuthError("This account is unavailable.")
        return await self._issue(
            session, user, False, _hash_token(secrets.token_urlsafe(32)), datetime.now(UTC)
        )

    async def _issue(
        self,
        session: AsyncSession,
        user: User,
        is_new_user: bool,
        launch_hash: str,
        auth_date: datetime,
    ) -> AuthenticatedSession:
        # 5. Generate cryptographically strong opaque bearer tokens
        raw_session_token = secrets.token_urlsafe(32)
        token_hash = _hash_token(raw_session_token)

        raw_csrf_token = secrets.token_urlsafe(32)
        csrf_token_hash = _hash_token(raw_csrf_token)

        now = datetime.now(tz=UTC)
        expires_at = now + timedelta(seconds=self._session_ttl_seconds)

        webapp_session = WebAppSession(
            id=new_id(),
            user_id=user.id,
            token_hash=token_hash,
            init_data_hash=launch_hash,
            telegram_auth_date=auth_date,
            created_at=now,
            last_seen_at=now,
            expires_at=expires_at,
            csrf_token_hash=csrf_token_hash,
            revoked_at=None,
        )

        persisted = await self._auth_repo.create_session(session, webapp_session)
        log.info(
            "webapp_session_created",
            session_id=str(persisted.id),
            user_id=str(user.id),
            is_new_user=is_new_user,
        )

        return AuthenticatedSession(
            session=persisted,
            user=user,
            is_new_user=is_new_user,
            raw_session_token=raw_session_token,
        )

    async def authenticate_token(
        self,
        session: AsyncSession,
        raw_token: str,
    ) -> tuple[WebAppSession, User]:
        """Authenticate an incoming opaque session token, touch last_seen_at, and return (session, user)."""
        if not raw_token or not raw_token.strip():
            raise SessionNotFoundError("Empty session token.")

        token_hash = _hash_token(raw_token)
        webapp_session = await self._auth_repo.get_session_by_token_hash(session, token_hash)
        if webapp_session is None:
            raise SessionNotFoundError("Session token not recognized.")

        if webapp_session.revoked_at is not None:
            raise SessionRevokedError("Session has been revoked.")

        now = datetime.now(tz=UTC)
        if webapp_session.expires_at <= now:
            raise SessionExpiredError("Session has expired.")

        # Ensure user account remains active
        try:
            await self._access_service.get_access_context(session, webapp_session.user_id)
        except (UserBlockedError, UserNotFoundError) as exc:
            raise UserBlockedAuthError(
                f"User {webapp_session.user_id} is blocked or inactive."
            ) from exc

        user = await self._user_repo.get_by_id(session, webapp_session.user_id)
        if user is None:
            raise UserBlockedAuthError(f"User {webapp_session.user_id} not found.")

        # Update last_seen_at
        if (now - webapp_session.last_seen_at).total_seconds() >= 30:
            await self._auth_repo.touch_session(session, webapp_session.id, now)

        return webapp_session, user

    async def revoke_session(self, session: AsyncSession, session_id: UUID) -> bool:
        """Revoke a specific session."""
        now = datetime.now(tz=UTC)
        revoked = await self._auth_repo.revoke_session(session, session_id, now)
        if revoked:
            log.info("webapp_session_revoked", session_id=str(session_id))
        return revoked

    async def revoke_all_user_sessions(self, session: AsyncSession, user_id: UUID) -> int:
        """Revoke all active sessions for a user."""
        now = datetime.now(tz=UTC)
        count = await self._auth_repo.revoke_all_user_sessions(session, user_id, now)
        log.info("webapp_all_user_sessions_revoked", user_id=str(user_id), count=count)
        return count
