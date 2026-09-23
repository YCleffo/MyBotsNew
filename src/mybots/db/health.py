from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

EXPECTED_ALEMBIC_REVISION = "0005_auth_webapp_sessions_and_rbac_manage"


async def check_database(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


async def get_alembic_revision(engine: AsyncEngine) -> str | None:
    async with engine.connect() as connection:
        exists = await connection.scalar(text("SELECT to_regclass('public.alembic_version')"))
        if exists is None:
            return None
        return await connection.scalar(text("SELECT version_num FROM alembic_version LIMIT 1"))


async def require_expected_schema(engine: AsyncEngine) -> None:
    revision = await get_alembic_revision(engine)
    if revision != EXPECTED_ALEMBIC_REVISION:
        raise RuntimeError(
            f"Database schema revision is {revision!r}; expected {EXPECTED_ALEMBIC_REVISION!r}. "
            "Run `alembic upgrade head` through the migration service."
        )
