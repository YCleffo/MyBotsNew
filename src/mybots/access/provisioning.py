"""UserProvisioningService — safe, concurrent-safe onboarding of Telegram identities.

Concurrency Strategy:
  PostgreSQL transaction advisory locks: ``SELECT pg_advisory_xact_lock(:key)``
  where key is ``inp.telegram_user_id`` (int64 / PostgreSQL BIGINT).

  When multiple transactions attempt to provision or resolve the same Telegram user
  simultaneously, PostgreSQL serializes them at the transaction boundary. The first
  transaction creates the domain user, default settings, default role ('user'),
  and Telegram identity. When the second transaction acquires the lock, it queries
  the database, immediately finds the committed identity from transaction 1,
  refreshes profile/last_seen_at fields, and returns the exact same user.

  Guarantees:
  1. Exactly one ``core.users`` row per Telegram user.
  2. Exactly one ``core.telegram_identities`` row per Telegram user.
  3. Returned ``user.id == identity.user_id``.
  4. Zero orphan users created after lost races.
  5. Default role ('user') assigned within the same durable transaction.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.access.repository import ROLE_USER, AccessRepository
from mybots.core.models import (
    TelegramIdentity,
    TelegramIdentityInput,
    User,
)

if TYPE_CHECKING:
    from mybots.db.repositories.users import UserRepository

log = structlog.get_logger(__name__)


class UserProvisioningService:
    """Application boundary for idempotent, race-free Telegram user provisioning."""

    def __init__(
        self,
        user_repository: UserRepository,
        access_repository: AccessRepository,
        default_role_code: str = ROLE_USER,
    ) -> None:
        self._user_repo = user_repository
        self._access_repo = access_repository
        self._default_role_code = default_role_code

    async def get_or_create_from_telegram_identity(
        self,
        session: AsyncSession,
        inp: TelegramIdentityInput,
    ) -> tuple[User, TelegramIdentity, bool]:
        """Atomically resolve or provision a Telegram identity and domain user.

        Returns (user, identity, created) where ``created=True`` only on first creation.
        """
        # Acquire PostgreSQL transaction-level advisory lock on telegram_user_id.
        # This serializes concurrent provisioning attempts for the same telegram ID across all processes.
        # In non-PostgreSQL dialects (e.g. SQLite unit tests), fallback to graceful no-op.
        bind = session.bind
        dialect = getattr(bind, "dialect", None)
        if dialect is not None and dialect.name == "postgresql":
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": inp.telegram_user_id},
            )

        # 1. Check if identity already exists under the lock
        existing = await self._user_repo.get_by_telegram_id(session, inp.telegram_user_id)
        if existing is not None:
            user, _ = existing
            identity = await self._user_repo.upsert_telegram_identity(session, user.id, inp)
            return user, identity, False

        # 2. Create domain user
        user = await self._user_repo.create_user(
            session=session,
            display_name=inp.first_name,
            locale=inp.language_code or "ru",
        )

        # 3. Create typed default settings
        await self._user_repo.create_default_settings(session, user.id)

        # 4. Assign default user role in the same durable transaction
        await self._access_repo.assign_role(
            session=session,
            user_id=user.id,
            role_code=self._default_role_code,
            granted_by_user_id=None,
        )

        # 5. Create telegram identity mapping
        identity = await self._user_repo.upsert_telegram_identity(session, user.id, inp)

        # Invariant verification
        if user.id != identity.user_id:
            raise RuntimeError(
                f"Provisioning invariant violated: user.id {user.id} != identity.user_id {identity.user_id}"
            )

        log.info(
            "user_provisioned_from_telegram",
            user_id=str(user.id),
            telegram_user_id=inp.telegram_user_id,
            role=self._default_role_code,
        )

        return user, identity, True
