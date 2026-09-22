from __future__ import annotations

import asyncio
import os
import subprocess

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


@pytest.mark.integration
@pytest.mark.asyncio
async def test_migration_bootstraps_expected_schema() -> None:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set MYBOTS_TEST_DATABASE_URL to run PostgreSQL migration integration test")

    env = os.environ.copy()
    # Alembic consumes POSTGRES_* via application settings; parse the URL through SQLAlchemy in future CI.
    # For local integration, provide POSTGRES_* consistently with MYBOTS_TEST_DATABASE_URL.
    await asyncio.to_thread(subprocess.run, ["alembic", "upgrade", "head"], check=True, env=env)

    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))
            assert revision == "0001_greenfield"
            jobs_table = await connection.scalar(text("SELECT to_regclass('jobs.jobs')"))
            assert jobs_table == "jobs.jobs"
            index_def = await connection.scalar(
                text(
                    "SELECT indexdef FROM pg_indexes WHERE schemaname='jobs' AND indexname='uq_jobs_type_idempotency'"
                )
            )
            assert index_def is not None and "UNIQUE INDEX" in index_def
    finally:
        await engine.dispose()
