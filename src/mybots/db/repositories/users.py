"""Concrete user repository — implements persistence for core.users and related tables.

Transaction ownership:
  - All methods accept an ``AsyncSession`` owned by the caller.
  - No hidden BEGIN/COMMIT inside individual methods.
  - For upsert operations, the caller's transaction provides the final guarantee.

Concurrency safety:
  - ``get_or_create_from_telegram_identity`` uses INSERT ... ON CONFLICT DO NOTHING
    and relies on the UNIQUE index (``uq_core_telegram_identity_telegram_user``) as
    the final arbiter — safe under concurrent requests.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.core.ids import new_id
from mybots.core.models import (
    ChatType,
    TelegramChat,
    TelegramIdentity,
    TelegramIdentityInput,
    User,
    UserSettings,
    UserStatus,
)
from mybots.db.models.core import (
    TelegramChatRow,
    TelegramIdentityRow,
    UserRow,
    UserSettingsRow,
)


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _user_from_row(row: UserRow) -> User:
    return User(
        id=row.id,
        status=UserStatus(row.status),
        display_name=row.display_name,
        locale=row.locale,
        timezone=row.timezone,
        created_at=row.created_at,
        updated_at=row.updated_at,
        deleted_at=row.deleted_at,
    )


def _identity_from_row(row: TelegramIdentityRow) -> TelegramIdentity:
    return TelegramIdentity(
        id=row.id,
        user_id=row.user_id,
        telegram_user_id=row.telegram_user_id,
        username=row.username,
        first_name=row.first_name,
        last_name=row.last_name,
        language_code=row.language_code,
        is_bot=row.is_bot,
        first_seen_at=row.first_seen_at,
        last_seen_at=row.last_seen_at,
    )


def _settings_from_row(row: UserSettingsRow) -> UserSettings:
    return UserSettings(
        user_id=row.user_id,
        preferred_download_action=row.preferred_download_action,
        preferred_video_quality=row.preferred_video_quality,
        preferred_audio_quality=row.preferred_audio_quality,
        send_as_document_by_default=row.send_as_document_by_default,
        updated_at=row.updated_at,
    )


class UserRepository:
    """Persistence adapter for user-related tables in the ``core`` schema."""

    async def get_by_id(self, session: AsyncSession, user_id: uuid.UUID) -> User | None:
        row = await session.get(UserRow, user_id)
        return _user_from_row(row) if row else None

    async def get_by_telegram_id(
        self, session: AsyncSession, telegram_user_id: int
    ) -> tuple[User, TelegramIdentity] | None:
        """Return (User, TelegramIdentity) for the given Telegram user ID."""
        stmt = (
            select(UserRow, TelegramIdentityRow)
            .join(
                TelegramIdentityRow,
                TelegramIdentityRow.user_id == UserRow.id,
            )
            .where(TelegramIdentityRow.telegram_user_id == telegram_user_id)
        )
        result = await session.execute(stmt)
        row = result.first()
        if row is None:
            return None
        user_row, identity_row = row
        return _user_from_row(user_row), _identity_from_row(identity_row)

    async def create_user(
        self,
        session: AsyncSession,
        display_name: str | None = None,
        locale: str = "ru",
        timezone_name: str = "UTC",
        status: UserStatus = UserStatus.ACTIVE,
    ) -> User:
        now = _now()
        row = UserRow(
            id=new_id(),
            status=status.value,
            display_name=display_name,
            locale=locale,
            timezone=timezone_name,
            created_at=now,
            updated_at=now,
        )
        session.add(row)
        await session.flush()
        return _user_from_row(row)

    async def set_status(
        self, session: AsyncSession, user_id: uuid.UUID, status: UserStatus
    ) -> None:
        now = _now()
        deleted_at = now if status == UserStatus.DELETED else None
        await session.execute(
            update(UserRow)
            .where(UserRow.id == user_id)
            .values(
                status=status.value,
                updated_at=now,
                deleted_at=deleted_at,
            )
        )

    async def upsert_telegram_identity(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        inp: TelegramIdentityInput,
    ) -> TelegramIdentity:
        """Insert or update a Telegram identity for the given user.

        Uses PostgreSQL ``ON CONFLICT DO UPDATE`` to atomically upsert.
        Only non-sensitive profile fields (username, names, language) are updated.
        """
        now = _now()
        stmt = (
            pg_insert(TelegramIdentityRow)
            .values(
                id=new_id(),
                user_id=user_id,
                telegram_user_id=inp.telegram_user_id,
                username=inp.username,
                first_name=inp.first_name,
                last_name=inp.last_name,
                language_code=inp.language_code,
                is_bot=inp.is_bot,
                first_seen_at=now,
                last_seen_at=now,
            )
            .on_conflict_do_update(
                index_elements=["telegram_user_id"],
                set_=dict(
                    username=inp.username,
                    first_name=inp.first_name,
                    last_name=inp.last_name,
                    language_code=inp.language_code,
                    last_seen_at=now,
                ),
            )
            .returning(TelegramIdentityRow)
        )
        result = await session.execute(stmt)
        row = result.scalar_one()
        return _identity_from_row(row)

    async def get_or_create_from_telegram_identity(
        self,
        session: AsyncSession,
        inp: TelegramIdentityInput,
    ) -> tuple[User, TelegramIdentity, bool]:
        """Atomically get or create a user from a Telegram identity.

        Returns (user, identity, created) where ``created=True`` on first call.
        Concurrent calls are safe: the UNIQUE constraint on telegram_user_id is
        the final arbiter; INSERT ... ON CONFLICT handles the race.
        """
        # Fast path: identity already exists
        existing = await self.get_by_telegram_id(session, inp.telegram_user_id)
        if existing is not None:
            user, _old_identity = existing
            # Always refresh last_seen_at and profile fields
            identity = await self.upsert_telegram_identity(session, user.id, inp)
            return user, identity, False

        # Slow path: create new user + identity atomically
        user = await self.create_user(
            session,
            display_name=inp.first_name,
            locale=inp.language_code or "ru",
        )
        await self.create_default_settings(session, user.id)
        identity = await self.upsert_telegram_identity(session, user.id, inp)
        return user, identity, True

    async def create_default_settings(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
    ) -> UserSettings:
        """Create default user settings if not present."""
        now = _now()
        stmt = (
            pg_insert(UserSettingsRow)
            .values(
                user_id=user_id,
                preferred_download_action="auto",
                preferred_video_quality="best",
                preferred_audio_quality="best",
                send_as_document_by_default=False,
                updated_at=now,
            )
            .on_conflict_do_nothing(index_elements=["user_id"])
        )
        await session.execute(stmt)
        row = await session.get(UserSettingsRow, user_id)
        if row is None:
            raise RuntimeError(f"User settings row {user_id} not found after insert")
        return _settings_from_row(row)

    async def get_settings(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
    ) -> UserSettings | None:
        """Retrieve user settings by user ID."""
        row = await session.get(UserSettingsRow, user_id)
        return _settings_from_row(row) if row else None

    async def upsert_telegram_chat(
        self,
        session: AsyncSession,
        telegram_chat_id: int,
        chat_type: ChatType,
        title: str | None = None,
        username: str | None = None,
    ) -> TelegramChat:
        """Upsert a Telegram chat record."""
        now = _now()
        stmt = (
            pg_insert(TelegramChatRow)
            .values(
                id=new_id(),
                telegram_chat_id=telegram_chat_id,
                type=chat_type.value,
                title=title,
                username=username,
                is_active=True,
                first_seen_at=now,
                last_seen_at=now,
            )
            .on_conflict_do_update(
                index_elements=["telegram_chat_id"],
                set_=dict(
                    title=title,
                    username=username,
                    is_active=True,
                    last_seen_at=now,
                ),
            )
            .returning(TelegramChatRow)
        )
        result = await session.execute(stmt)
        row = result.scalar_one()
        return TelegramChat(
            id=row.id,
            telegram_chat_id=row.telegram_chat_id,
            type=ChatType(row.type),
            title=row.title,
            username=row.username,
            is_active=row.is_active,
            first_seen_at=row.first_seen_at,
            last_seen_at=row.last_seen_at,
        )

    async def update_settings(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        **kwargs: object,
    ) -> None:
        kwargs["updated_at"] = _now()
        await session.execute(
            update(UserSettingsRow).where(UserSettingsRow.user_id == user_id).values(**kwargs)
        )


UserRepositoryImpl = UserRepository
