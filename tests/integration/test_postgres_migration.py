from __future__ import annotations

import asyncio
import os
import subprocess
import sys

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from mybots.db.health import EXPECTED_ALEMBIC_REVISION

SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "src"))


@pytest.mark.integration
@pytest.mark.asyncio
async def test_migration_bootstraps_expected_schema() -> None:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set MYBOTS_TEST_DATABASE_URL to run PostgreSQL migration integration test")

    env = os.environ.copy()
    current_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{SRC_DIR}{os.pathsep}{current_pythonpath}" if current_pythonpath else SRC_DIR
    )

    parsed = make_url(url)
    if parsed.host:
        env["POSTGRES_HOST"] = parsed.host
    if parsed.port:
        env["POSTGRES_PORT"] = str(parsed.port)
    if parsed.username:
        env["POSTGRES_USER"] = parsed.username
    if parsed.password:
        env["POSTGRES_PASSWORD"] = parsed.password
    if parsed.database:
        env["POSTGRES_DB"] = parsed.database

    await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        check=True,
        env=env,
    )

    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))
            assert revision == EXPECTED_ALEMBIC_REVISION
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
