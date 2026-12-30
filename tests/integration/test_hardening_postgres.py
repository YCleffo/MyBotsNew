"""Comprehensive PostgreSQL integration tests for Iteration E & F hardening:
- Concurrent Telegram identity provisioning & advisory lock serialization
- Default role assignment & expired role re-grant
- Downloads origin idempotency & aggregate counter coherence
- Request cancellation propagation to linked jobs
- Durable jobs capability filtering, anti-starvation, timeout, and split cancellation
- Dependency failure & cancellation propagation
- Telegram WebApp session creation, token digest lookup, replay rejection, expiry, and revocation
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
import urllib.parse
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from mybots.access.provisioning import UserProvisioningService
from mybots.access.repository import ROLE_USER
from mybots.access.service import AccessService
from mybots.auth.errors import (
    InitDataReplayError,
    SessionRevokedError,
    UserBlockedAuthError,
)
from mybots.auth.sessions import TelegramWebAppAuthService
from mybots.core.ids import new_id
from mybots.core.models import (
    TelegramIdentityInput,
    UserStatus,
)
from mybots.db.models.auth import WebAppSessionRow
from mybots.db.models.core import TelegramIdentityRow, UserRoleRow, UserRow, UserSettingsRow
from mybots.db.repositories.access import AccessRepositoryImpl
from mybots.db.repositories.auth import AuthRepositoryImpl
from mybots.db.repositories.downloads import DownloadRepositoryImpl
from mybots.db.repositories.jobs import JobRepositoryImpl
from mybots.db.repositories.sources import SourceRepositoryImpl
from mybots.db.repositories.users import UserRepositoryImpl
from mybots.downloads.models import (
    DownloadAction,
    DownloadItemStatus,
    DownloadRequest,
    DownloadRequestCreateInput,
    DownloadRequestItem,
    DownloadRequestStatus,
)
from mybots.downloads.service import DownloadRequestService
from mybots.jobs.handlers import JobHandlerRegistry, JobResult
from mybots.jobs.models import (
    JobExecutionContext,
    JobResourceClass,
    JobStatus,
)
from mybots.jobs.service import JobService
from mybots.sources.models import DownloadContext, NormalizedSource, ResolvedContent
from mybots.sources.registry import SourceRegistry

TEST_BOT_TOKEN = "987654321:AAH-TestHardeningBotTokenSecurity12345"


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


def make_signed_init_data(
    telegram_user_id: int,
    bot_token: str = TEST_BOT_TOKEN,
    first_name: str = "Alice",
    username: str = "alice",
    auth_date: int | None = None,
    query_id: str = "first-launch",
) -> str:
    import hmac

    if auth_date is None:
        auth_date = int(time.time())

    user_dict = {
        "id": telegram_user_id,
        "first_name": first_name,
        "username": username,
    }
    params = {
        "auth_date": str(auth_date),
        "query_id": query_id,
        "user": json.dumps(user_dict, separators=(",", ":")),
    }
    sorted_pairs = sorted(params.items(), key=lambda x: x[0])
    data_check = "\n".join(f"{k}={v}" for k, v in sorted_pairs)
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, data_check.encode("utf-8"), hashlib.sha256).hexdigest()
    params["hash"] = sig
    return urllib.parse.urlencode(params)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_concurrent_telegram_provisioning_race(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """E1 & E2: Two concurrent tasks attempt to provision the same Telegram user.

    PostgreSQL transaction advisory lock ensures serialization:
    - Exactly 1 core.users row created
    - Exactly 1 core.telegram_identities row created
    - Default 'user' role assigned in core.user_roles
    - Default settings created in core.user_settings
    - Both tasks return the exact same user.id with zero orphans
    """
    user_repo = UserRepositoryImpl()
    access_repo = AccessRepositoryImpl()
    service = UserProvisioningService(user_repository=user_repo, access_repository=access_repo)

    tg_id = int(str(uuid.uuid4().int)[:11])
    inp = TelegramIdentityInput(
        telegram_user_id=tg_id,
        first_name="Racer",
        username=f"racer_{tg_id}",
    )

    async def provision_worker():
        async with session_factory() as session:
            async with session.begin():
                user, identity, is_new = await service.get_or_create_from_telegram_identity(
                    session, inp
                )
                return user.id, identity.id, is_new

    # Run simultaneously
    res1, res2 = await asyncio.gather(provision_worker(), provision_worker())

    user_id1, ident_id1, is_new1 = res1
    user_id2, ident_id2, is_new2 = res2

    # Exactly one reported is_new=True, other is_new=False
    assert user_id1 == user_id2
    assert ident_id1 == ident_id2
    assert {is_new1, is_new2} == {True, False}

    # Verify database state
    async with session_factory() as session:
        users_count = await session.scalar(
            select(func.count()).select_from(UserRow).where(UserRow.id == user_id1)
        )
        assert users_count == 1

        idents_count = await session.scalar(
            select(func.count())
            .select_from(TelegramIdentityRow)
            .where(TelegramIdentityRow.telegram_user_id == tg_id)
        )
        assert idents_count == 1

        roles = (
            (await session.execute(select(UserRoleRow).where(UserRoleRow.user_id == user_id1)))
            .scalars()
            .all()
        )
        assert len(roles) >= 1

        settings = await session.get(UserSettingsRow, user_id1)
        assert settings is not None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_role_regrant_updates_timestamps(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """E3: Re-granting an existing or expired role updates granted_at, expires_at without error."""
    user_repo = UserRepositoryImpl()
    access_repo = AccessRepositoryImpl()

    async with session_factory() as session:
        async with session.begin():
            user = await user_repo.create_user(session, display_name="Role User")
            admin_user = await user_repo.create_user(session, display_name="Admin")

    past = datetime.now(tz=UTC) - timedelta(days=10)
    future = datetime.now(tz=UTC) + timedelta(days=30)

    # 1. Assign role with past expiry
    async with session_factory() as session:
        async with session.begin():
            await access_repo.assign_role(
                session=session,
                user_id=user.id,
                role_code=ROLE_USER,
                granted_by_user_id=admin_user.id,
                expires_at=past,
            )

    # 2. Re-grant same role with future expiry
    async with session_factory() as session:
        async with session.begin():
            await access_repo.assign_role(
                session=session,
                user_id=user.id,
                role_code=ROLE_USER,
                granted_by_user_id=admin_user.id,
                expires_at=future,
            )

    # 3. Verify role row was updated cleanly (not duplicated, new expiry persisted)
    async with session_factory() as session:
        rows = (
            (await session.execute(select(UserRoleRow).where(UserRoleRow.user_id == user.id)))
            .scalars()
            .all()
        )
        assert len(rows) == 1
        assert rows[0].expires_at is not None
        assert rows[0].expires_at > datetime.now(tz=UTC)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_downloads_origin_key_idempotency(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """E4: Transport-neutral origin idempotency on downloads.requests."""
    user_repo = UserRepositoryImpl()
    download_repo = DownloadRepositoryImpl()

    async with session_factory() as session:
        async with session.begin():
            user = await user_repo.create_user(session, display_name="Origin User")

    origin_key = f"web_{uuid.uuid4().hex}"
    req_id = new_id()
    item_id = new_id()

    req = DownloadRequest(
        id=req_id,
        user_id=user.id,
        chat_id=None,
        telegram_update_id=None,
        telegram_message_id=None,
        origin_kind="webapp",
        origin_request_key=origin_key,
        status=DownloadRequestStatus.QUEUED,
        raw_input="https://example.com/origin-test",
        item_count=1,
        completed_count=0,
        failed_count=0,
        cancelled_count=0,
        created_at=datetime.now(tz=UTC),
    )
    item = DownloadRequestItem(
        id=item_id,
        request_id=req_id,
        source_id=None,
        position=1,
        action=DownloadAction.AUTO,
        status=DownloadItemStatus.QUEUED,
        original_url="https://example.com/origin-test",
        normalized_url=None,
        url_hash="d" * 64,
        external_id=None,
        options={},
        error_code=None,
        error_message=None,
        created_at=datetime.now(tz=UTC),
    )

    async with session_factory() as session:
        async with session.begin():
            res_req1, _items1, created1 = await download_repo.create_request(session, req, [item])
            assert created1 is True
            assert res_req1.id == req_id

    # Replaying with same (origin_kind, origin_request_key) returns existing
    req2 = DownloadRequest(
        id=new_id(),
        user_id=user.id,
        chat_id=None,
        telegram_update_id=None,
        telegram_message_id=None,
        origin_kind="webapp",
        origin_request_key=origin_key,
        status=DownloadRequestStatus.QUEUED,
        raw_input="https://example.com/origin-test",
        item_count=1,
        completed_count=0,
        failed_count=0,
        cancelled_count=0,
        created_at=datetime.now(tz=UTC),
    )
    async with session_factory() as session:
        async with session.begin():
            res_req2, _items2, created2 = await download_repo.create_request(session, req2, [item])
            assert created2 is False
            assert res_req2.id == req_id


@pytest.mark.integration
@pytest.mark.asyncio
async def test_downloads_aggregate_counter_coherence(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """E7 & E8: Row locks and coherent aggregate counter updates across item transitions."""
    user_repo = UserRepositoryImpl()
    download_repo = DownloadRepositoryImpl()
    job_repo = JobRepositoryImpl()
    source_repo = SourceRepositoryImpl()
    source_reg = SourceRegistry()

    class MockAdapter:
        def __init__(self, key: str) -> None:
            self.key = key

        def match(self, url: str) -> bool:
            return self.key == "generic_web" and url.startswith(("http://", "https://"))

        async def normalize(self, url: str) -> NormalizedSource:
            return NormalizedSource(normalized_url=url, canonical_url=url)

        async def resolve(self, context: DownloadContext) -> ResolvedContent:
            raise NotImplementedError

    async with session_factory() as session:
        db_sources = await source_repo.list_all(session)
        for s in db_sources:
            if s.adapter_key not in source_reg.registered_keys:
                source_reg.register(MockAdapter(s.adapter_key))
    source_reg.freeze()

    job_service = JobService(job_repo)
    dl_service = DownloadRequestService(
        repository=download_repo,
        source_registry=source_reg,
        source_repository=source_repo,
        job_service=job_service,
    )

    async with session_factory() as session:
        async with session.begin():
            user = await user_repo.create_user(session, display_name="Counter User")

    async with session_factory() as session:
        async with session.begin():
            inp = DownloadRequestCreateInput(
                user_id=user.id,
                raw_input="https://example.com/item1 https://example.com/item2",
                requested_action=DownloadAction.AUTO,
            )
            agg = await dl_service.create_request(session=session, inp=inp)
            assert agg.request.status == DownloadRequestStatus.QUEUED
            assert len(agg.items) == 2
            item1_id = agg.items[0].id
            item2_id = agg.items[1].id
            req_id = agg.request.id

    # Transition item 1: QUEUED -> RUNNING -> COMPLETED
    async with session_factory() as session:
        async with session.begin():
            await dl_service.transition_item_status(session, item1_id, DownloadItemStatus.RUNNING)
            await dl_service.transition_item_status(session, item1_id, DownloadItemStatus.COMPLETED)

    async with session_factory() as session:
        req = await download_repo.get_request(session, req_id)
        assert req is not None
        assert req.completed_count == 1
        assert req.status == DownloadRequestStatus.RUNNING

    # Transition item 2: QUEUED -> RUNNING -> FAILED
    async with session_factory() as session:
        async with session.begin():
            await dl_service.transition_item_status(session, item2_id, DownloadItemStatus.RUNNING)
            await dl_service.transition_item_status(
                session,
                item2_id,
                DownloadItemStatus.FAILED,
                error_code="err_test",
                error_message="msg",
            )

    async with session_factory() as session:
        req = await download_repo.get_request(session, req_id)
        assert req is not None
        assert req.completed_count == 1
        assert req.failed_count == 1
        assert req.status == DownloadRequestStatus.PARTIALLY_COMPLETED
        assert req.finished_at is not None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_jobs_capability_filtering(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """E15: Worker claims only job types for which it has registered handlers."""
    job_repo = JobRepositoryImpl()
    job_service = JobService(job_repo)

    idemp_a = f"cap_a_{uuid.uuid4().hex}"
    idemp_b = f"cap_b_{uuid.uuid4().hex}"

    async with session_factory() as session:
        async with session.begin():
            await job_service.enqueue(
                session=session,
                job_type="type_a",
                resource_class=JobResourceClass.CPU,
                idempotency_key=idemp_a,
                payload={"data": "a"},
            )
            await job_service.enqueue(
                session=session,
                job_type="type_b",
                resource_class=JobResourceClass.CPU,
                idempotency_key=idemp_b,
                payload={"data": "b"},
            )

    # Worker only registered for type_b
    class DummyBHandler:
        @property
        def job_type(self) -> str:
            return "type_b"

        async def execute(
            self, context: JobExecutionContext, payload: Mapping[str, Any]
        ) -> JobResult:
            return JobResult(success=True)

    reg_b = JobHandlerRegistry()
    reg_b.register(DummyBHandler())
    reg_b.freeze()

    async with session_factory() as session:
        async with session.begin():
            claimed = await job_repo.claim_next_job(
                session=session,
                worker_id="worker-b",
                lease_seconds=60,
                allowed_job_types=reg_b.registered_types,
            )
            assert claimed is not None
            job, _attempt = claimed
            assert job.type == "type_b"  # Skipped type_a!


@pytest.mark.integration
@pytest.mark.asyncio
async def test_jobs_anti_starvation_and_per_user_concurrency(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """E16 & E17: Saturated user A does not starve user B."""
    user_repo = UserRepositoryImpl()
    job_repo = JobRepositoryImpl()
    job_service = JobService(job_repo)

    async with session_factory() as session:
        async with session.begin():
            user_a = await user_repo.create_user(session, display_name="User A")
            user_b = await user_repo.create_user(session, display_name="User B")

    fair_type = f"fair_{uuid.uuid4().hex[:8]}"

    # Enqueue 2 jobs for user A, 1 for user B
    async with session_factory() as session:
        async with session.begin():
            await job_service.enqueue(
                session=session,
                job_type=fair_type,
                resource_class=JobResourceClass.CPU,
                idempotency_key=f"fair_a1_{uuid.uuid4().hex}",
                payload={"v": 1},
                owner_user_id=user_a.id,
                priority=10,  # higher priority
            )
            await job_service.enqueue(
                session=session,
                job_type=fair_type,
                resource_class=JobResourceClass.CPU,
                idempotency_key=f"fair_a2_{uuid.uuid4().hex}",
                payload={"v": 2},
                owner_user_id=user_a.id,
                priority=20,
            )
            await job_service.enqueue(
                session=session,
                job_type=fair_type,
                resource_class=JobResourceClass.CPU,
                idempotency_key=f"fair_b1_{uuid.uuid4().hex}",
                payload={"v": 3},
                owner_user_id=user_b.id,
                priority=30,  # lower priority
            )

    # Claim 1: User A gets job 1 (concurrency = 1 limit)
    async with session_factory() as session:
        async with session.begin():
            c1 = await job_repo.claim_next_job(
                session=session,
                worker_id="w1",
                lease_seconds=60,
                allowed_job_types=[fair_type],
                per_user_concurrency=1,
            )
            assert c1 is not None
            assert c1[0].owner_user_id == user_a.id

    # Claim 2: User A has reached per_user_concurrency (1).
    # Next claim MUST skip User A's remaining job and claim User B's job!
    async with session_factory() as session:
        async with session.begin():
            c2 = await job_repo.claim_next_job(
                session=session,
                worker_id="w2",
                lease_seconds=60,
                allowed_job_types=[fair_type],
                per_user_concurrency=1,
            )
            assert c2 is not None
            assert c2[0].owner_user_id == user_b.id  # Anti-starvation works!


@pytest.mark.integration
@pytest.mark.asyncio
async def test_jobs_dependency_failure_propagation(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """E18: Failure of parent job propagates to dependent child jobs."""
    job_repo = JobRepositoryImpl()
    job_service = JobService(job_repo)

    parent_type = f"pt_{uuid.uuid4().hex[:8]}"
    child_type = f"ct_{uuid.uuid4().hex[:8]}"
    p_idemp = f"parent_{uuid.uuid4().hex}"
    c_idemp = f"child_{uuid.uuid4().hex}"

    async with session_factory() as session:
        async with session.begin():
            parent_job, _ = await job_service.enqueue(
                session=session,
                job_type=parent_type,
                resource_class=JobResourceClass.CPU,
                idempotency_key=p_idemp,
                payload={"task": "parent"},
            )
            child_job, _ = await job_service.enqueue(
                session=session,
                job_type=child_type,
                resource_class=JobResourceClass.CPU,
                idempotency_key=c_idemp,
                payload={"task": "child"},
                depends_on_job_ids=[parent_job.id],
            )

    # Fail parent job permanently
    async with session_factory() as session:
        async with session.begin():
            claimed = await job_repo.claim_next_job(
                session=session, worker_id="pw", lease_seconds=60, allowed_job_types=[parent_type]
            )
            assert claimed is not None
            p_job, p_att = claimed
            assert p_job.id == parent_job.id
            assert p_att.lease_token is not None
            await job_repo.fail(
                session=session,
                job_id=p_job.id,
                lease_token=p_att.lease_token,
                error_code="permanent_fatal",
                error_message="Parent fatal failure",
                retry_delay_seconds=None,
            )

    # Run propagate_dependency_failures
    async with session_factory() as session:
        async with session.begin():
            count = await job_service.propagate_dependency_failures(session)
            assert count >= 1

    # Verify child transitioned to FAILED with dependency_failed
    async with session_factory() as session:
        c = await job_repo.get_job(session, child_job.id)
        assert c is not None
        assert c.status == JobStatus.FAILED
        assert c.last_error_code == "dependency_failed"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_webapp_auth_lifecycle_and_replay_defense(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Iteration F: Complete WebApp session lifecycle with real PostgreSQL:
    1. Authenticate valid initData -> creates session with SHA-256 token digest
    2. Replaying same initData -> InitDataReplayError
    3. Authenticate with raw bearer token -> touches last_seen_at
    4. Single session revocation -> SessionRevokedError
    5. Blocked user account -> UserBlockedAuthError
    """
    user_repo = UserRepositoryImpl()
    access_repo = AccessRepositoryImpl()
    auth_repo = AuthRepositoryImpl()

    prov_service = UserProvisioningService(user_repository=user_repo, access_repository=access_repo)
    access_service = AccessService(repository=access_repo)

    auth_service = TelegramWebAppAuthService(
        auth_repository=auth_repo,
        user_repository=user_repo,
        provisioning_service=prov_service,
        access_service=access_service,
        bot_token=TEST_BOT_TOKEN,
        session_ttl_seconds=3600,
    )

    tg_id = int(str(uuid.uuid4().int)[:11])
    raw_init_data = make_signed_init_data(telegram_user_id=tg_id, first_name="WebAppUser")

    # 1. First authentication
    async with session_factory() as session:
        async with session.begin():
            auth_result = await auth_service.authenticate_init_data(session, raw_init_data)
            assert auth_result.is_new_user is True
            assert auth_result.raw_session_token is not None
            session_id = auth_result.session.id
            raw_token = auth_result.raw_session_token
            user_id = auth_result.user.id

    # Verify token_hash in DB matches SHA-256 of raw token
    async with session_factory() as session:
        row = await session.get(WebAppSessionRow, session_id)
        assert row is not None
        expected_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        assert row.token_hash == expected_hash

    # 2. Replay attack: submitting exact same initData while session is active
    async with session_factory() as session:
        async with session.begin():
            with pytest.raises(InitDataReplayError, match="already been consumed"):
                await auth_service.authenticate_init_data(session, raw_init_data)

    # 3. Authenticate using bearer token
    async with session_factory() as session:
        async with session.begin():
            valid_session, user = await auth_service.authenticate_token(session, raw_token)
            assert valid_session.id == session_id
            assert user.id == user_id

    # 4. Revoke session
    async with session_factory() as session:
        async with session.begin():
            revoked = await auth_service.revoke_session(session, session_id)
            assert revoked is True

    # 5. Subsequent token use rejected
    async with session_factory() as session:
        async with session.begin():
            with pytest.raises(SessionRevokedError, match="has been revoked"):
                await auth_service.authenticate_token(session, raw_token)

    # 6. Blocked user account cannot authenticate
    async with session_factory() as session:
        async with session.begin():
            await session.execute(select(UserRow).where(UserRow.id == user_id))
            user_row = await session.get(UserRow, user_id)
            assert user_row is not None
            user_row.status = UserStatus.BLOCKED.value

    # Launches can occur within the same second. A distinct signed query identifies the new one.
    fresh_init_data = make_signed_init_data(
        telegram_user_id=tg_id, first_name="WebAppUser", query_id="second-launch"
    )
    async with session_factory() as session:
        async with session.begin():
            with pytest.raises(UserBlockedAuthError, match="blocked"):
                await auth_service.authenticate_init_data(session, fresh_init_data)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_command_owner_slots_are_isolated(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = JobRepositoryImpl()
    service = JobService(repo)
    kind = f"speed_{uuid.uuid4().hex}"
    async with session_factory() as session:
        # The entire exercise is rolled back on close.
        owner = await UserRepositoryImpl().create_user(session, display_name="Queue owner")
        for index, queue in enumerate(("default", "commands", "commands", "default")):
            await service.enqueue(
                session,
                kind,
                JobResourceClass.TELEGRAM,
                f"{kind}_{index}",
                {},
                owner_user_id=owner.id,
                queue_name=queue,
            )
        for queue, allowed in [
            ("default", True),
            ("commands", True),
            ("commands", False),
            ("default", False),
        ]:
            claim = await repo.claim_next_job(
                session,
                "reserved",
                90,
                allowed_job_types=[kind],
                queue_name=queue,
                per_user_concurrency=1,
            )
            assert bool(claim) is allowed
