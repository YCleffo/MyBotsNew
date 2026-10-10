"""Integration tests for Phase 3: Core User, Access, and Sources with PostgreSQL."""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from mybots.access.repository import PERM_DOWNLOADS_CREATE, ROLE_ADMIN, ROLE_USER
from mybots.core.ids import new_id
from mybots.core.models import TelegramIdentityInput
from mybots.db.models.core import PermissionRow, RoleRow
from mybots.db.repositories.access import AccessRepositoryImpl
from mybots.db.repositories.sources import SourceRepositoryImpl
from mybots.db.repositories.users import UserRepositoryImpl


@pytest.fixture(scope="module")
def db_url() -> str:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set MYBOTS_TEST_DATABASE_URL to run PostgreSQL integration tests")
    return url


@pytest.fixture
async def session_factory(db_url: str):
    engine = create_async_engine(db_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_rbac_seed_exists(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        # Check system roles
        roles = (await session.execute(select(RoleRow.code))).scalars().all()
        assert ROLE_USER in roles
        assert ROLE_ADMIN in roles

        # Check permissions
        perms = (await session.execute(select(PermissionRow.code))).scalars().all()
        assert PERM_DOWNLOADS_CREATE in perms


@pytest.mark.integration
@pytest.mark.asyncio
async def test_user_provisioning_and_identity_idempotency(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = UserRepositoryImpl()
    tg_id = int(str(uuid.uuid4().int)[:12])  # unique random bigint

    inp = TelegramIdentityInput(
        telegram_user_id=tg_id,
        username="integration_user",
        first_name="Integration",
    )

    async with session_factory() as session:
        async with session.begin():
            user1, ident1, created1 = await repo.get_or_create_from_telegram_identity(session, inp)
            assert created1 is True
            assert user1.is_active is True
            assert ident1.telegram_user_id == tg_id

    async with session_factory() as session:
        async with session.begin():
            user2, ident2, created2 = await repo.get_or_create_from_telegram_identity(session, inp)
            assert created2 is False
            assert user2.id == user1.id
            assert ident2.id == ident1.id


@pytest.mark.integration
@pytest.mark.asyncio
async def test_role_assignment_and_removal(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_repo = UserRepositoryImpl()
    access_repo = AccessRepositoryImpl()

    async with session_factory() as session:
        async with session.begin():
            user = await user_repo.create_user(session, display_name="Test RBAC")

        async with session.begin():
            # Initial context
            ctx = await access_repo.get_access_context(session, user.id)
            assert ctx is not None
            assert len(ctx.roles) == 0

            # Assign role
            await access_repo.assign_role(session, user.id, ROLE_USER)

        async with session.begin():
            ctx = await access_repo.get_access_context(session, user.id)
            assert ctx is not None
            assert ROLE_USER in ctx.roles
            assert PERM_DOWNLOADS_CREATE in ctx.permissions

            # Duplicate assign is safe
            await access_repo.assign_role(session, user.id, ROLE_USER)

            # Remove role
            await access_repo.remove_role(session, user.id, ROLE_USER)

        async with session.begin():
            ctx = await access_repo.get_access_context(session, user.id)
            assert ctx is not None
            assert ROLE_USER not in ctx.roles


@pytest.mark.integration
@pytest.mark.asyncio
async def test_source_repository_crud(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    source_repo = SourceRepositoryImpl()
    test_key = f"src_{uuid.uuid4().hex[:8]}"

    async with session_factory() as session:
        async with session.begin():
            # Insert direct source row for testing
            s_id = new_id()
            await session.execute(
                text(
                    """
                    INSERT INTO sources.sources (id, key, title, adapter_key, enabled, sort_order)
                    VALUES (:id, :key, :title, :adapter_key, :enabled, :sort_order)
                    """
                ),
                {
                    "id": s_id,
                    "key": test_key,
                    "title": "Integration Test Source",
                    "adapter_key": f"dummy_test_{uuid.uuid4().hex[:8]}",
                    "enabled": True,
                    "sort_order": 15,
                },
            )

        try:
            async with session.begin():
                source = await source_repo.get_by_key(session, test_key)
                assert source is not None
                assert source.enabled is True

                await source_repo.set_enabled(session, source.id, False)

            async with session.begin():
                disabled = await source_repo.get_by_key(session, test_key)
                assert disabled is not None
                assert disabled.enabled is False
        finally:
            async with session.begin():
                await session.execute(
                    text("DELETE FROM sources.sources WHERE id = :id"), {"id": s_id}
                )
