"""Cross-session proof for auth leases and active-job deduplication."""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from mybots.db.repositories.jobs import JobRepositoryImpl
from mybots.jobs.models import JobResourceClass
from mybots.jobs.service import JobService
from mybots.sources.access.models import (
    FailureScope,
    ProfileHealthState,
    SourceAccessFailure,
    SourceAccessFailureKind,
    SourceAuthPolicy,
)
from mybots.sources.access.planner import AuthAttemptPlanner
from mybots.sources.access.pool import CookieProfileRegistry
from mybots.sources.access.repository import AuthProfileRepository
from mybots.sources.access.service import SourceAccessService
from mybots.sources.backends.yt_dlp import YtDlpExecutionError
from mybots.sources.instagram.extractor import classify_error


@pytest.mark.integration
async def test_instagram_cooldown_and_challenge_survive_new_service(tmp_path: Path) -> None:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Disposable PostgreSQL is required")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    repository = AuthProfileRepository()
    source = f"test_{uuid.uuid4().hex[:12]}"
    root = tmp_path / source
    root.mkdir()
    for name in ("a", "b"):
        (root / f"{name}.txt").write_text(
            "# Netscape HTTP Cookie File\n"
            ".instagram.com\tTRUE\t/\tTRUE\t2147483647\tfixture\t" + name + "\n",
            encoding="ascii",
        )

    def new_service() -> SourceAccessService:
        pool = CookieProfileRegistry(tmp_path, repository=repository, session_factory=sessions)
        return SourceAccessService(pool, repository, AuthAttemptPlanner(), sessions)

    calls: list[bool] = []

    async def private_then_challenge(cookies: Path | None) -> str:
        calls.append(cookies is not None)
        message = "This is a private post" if cookies is None else "challenge_required"
        raise classify_error(
            YtDlpExecutionError("failed", 1, message), authenticated=cookies is not None
        )

    policy = SourceAuthPolicy.ANONYMOUS_THEN_COOKIE_POOL
    service = new_service()
    try:
        with pytest.raises(SourceAccessFailure) as challenge:
            await service.execute_access(
                source, policy, private_then_challenge, persist_source_cooldown=True
            )
        assert challenge.value.kind == SourceAccessFailureKind.CHALLENGE_REQUIRED
        assert calls == [False, True]
        async with sessions() as session:
            states = await repository.get_health_map(session, source)
            assert await repository.source_cooldown_remaining(session, source) > 0
        assert {state.state for state in states.values()} == {
            ProfileHealthState.UNKNOWN,
            ProfileHealthState.QUARANTINED,
        }

        async def rate_limited(cookies: Path | None) -> str:
            assert cookies is None
            raise classify_error(YtDlpExecutionError("failed", 1, "HTTP Error 429"))

        limited_source = source + "_rate"
        with pytest.raises(SourceAccessFailure) as first:
            await service.execute_access(
                limited_source, policy, rate_limited, persist_source_cooldown=True
            )
        assert first.value.scope == FailureScope.SOURCE
        assert first.value.kind == SourceAccessFailureKind.RATE_LIMITED
        with pytest.raises(SourceAccessFailure) as after_restart:
            await new_service().execute_access(
                limited_source, policy, private_then_challenge, persist_source_cooldown=True
            )
        assert 0 < (after_restart.value.cooldown_seconds or 0) <= 60
        assert calls == [False, True]
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_profile_lease_is_exclusive_and_stale_release_cannot_unlock() -> None:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Disposable PostgreSQL is required")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    repository = AuthProfileRepository()
    source_key = f"test_{uuid.uuid4().hex[:12]}"
    profile_key = uuid.uuid4().hex
    try:

        async def claim(owner: str) -> uuid.UUID | None:
            async with sessions() as session:
                async with session.begin():
                    return await repository.acquire_lease(
                        session, source_key, profile_key, owner, lease_seconds=60
                    )

        first, second = await asyncio.gather(claim("worker-a"), claim("worker-b"))
        tokens = [token for token in (first, second) if token is not None]
        assert len(tokens) == 1
        assert await claim("worker-c") is None

        async with sessions() as session:
            async with session.begin():
                row = await repository.get_or_create(session, source_key, profile_key)
                row.lease_until = datetime.now(UTC) - timedelta(seconds=1)
        replacement = await claim("worker-d")
        assert replacement is not None and replacement != tokens[0]
        async with sessions() as session:
            async with session.begin():
                assert not await repository.release_lease(
                    session, source_key, profile_key, tokens[0]
                )
                row = await repository.get_or_create(session, source_key, profile_key)
                assert row.lease_token == replacement
                assert await repository.release_lease(session, source_key, profile_key, replacement)
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_profile_material_revision_resets_durable_invalid_state() -> None:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Disposable PostgreSQL is required")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    repository = AuthProfileRepository()
    source_key = f"test_{uuid.uuid4().hex[:12]}"
    profile_key = uuid.uuid4().hex
    try:
        async with sessions() as session:
            async with session.begin():
                await repository.reset_modified_profile(
                    session, source_key, profile_key, "revision-a"
                )
                await repository.record_failure(
                    session,
                    source_key,
                    profile_key,
                    SourceAccessFailureKind.AUTH_INVALID,
                    300,
                    invalid=True,
                )
        async with sessions() as session:
            async with session.begin():
                await repository.reset_modified_profile(
                    session, source_key, profile_key, "revision-b"
                )
                row = await repository.get_or_create(session, source_key, profile_key)
                assert row.state == ProfileHealthState.UNKNOWN.value
                assert row.consecutive_failures == 0
                assert row.material_revision == "revision-b"
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_active_dedupe_serializes_two_independent_sessions() -> None:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Disposable PostgreSQL is required")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    service = JobService(JobRepositoryImpl())
    dedupe_key = f"race:{uuid.uuid4().hex}"
    try:

        async def enqueue() -> tuple[uuid.UUID, bool]:
            async with sessions() as session:
                async with session.begin():
                    job, created = await service.enqueue(
                        session,
                        "dedupe_probe",
                        JobResourceClass.IO,
                        f"probe:{uuid.uuid4().hex}",
                        {"probe": True},
                        dedupe_key=dedupe_key,
                    )
                    return job.id, created

        first, second = await asyncio.gather(enqueue(), enqueue())
        assert first[0] == second[0]
        assert first[1] != second[1]
    finally:
        await engine.dispose()
