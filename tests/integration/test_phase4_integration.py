"""PostgreSQL integration tests for Phase 4: Download Requests and Request Items."""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from mybots.core.ids import new_id
from mybots.db.repositories.downloads import DownloadRepositoryImpl
from mybots.db.repositories.users import UserRepositoryImpl
from mybots.downloads.models import (
    DownloadAction,
    DownloadItemStatus,
    DownloadRequest,
    DownloadRequestItem,
    DownloadRequestStatus,
)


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
async def test_telegram_update_idempotency(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_repo = UserRepositoryImpl()
    download_repo = DownloadRepositoryImpl()

    async with session_factory() as session:
        async with session.begin():
            user = await user_repo.create_user(session, display_name="Test DL User")

    update_id = int(str(uuid.uuid4().int)[:10])
    req_id1 = new_id()
    item_id1 = new_id()

    req1 = DownloadRequest(
        id=req_id1,
        user_id=user.id,
        chat_id=None,
        telegram_update_id=update_id,
        telegram_message_id=1001,
        status=DownloadRequestStatus.RECEIVED,
        requested_action=DownloadAction.AUTO,
        raw_input="https://example.com/v1",
        item_count=1,
        completed_count=0,
        failed_count=0,
        cancelled_count=0,
        created_at=user.created_at,
    )
    item1 = DownloadRequestItem(
        id=item_id1,
        request_id=req_id1,
        source_id=None,
        position=1,
        action=DownloadAction.AUTO,
        status=DownloadItemStatus.RECEIVED,
        original_url="https://example.com/v1",
        normalized_url=None,
        url_hash="a" * 64,
        external_id=None,
        options={},
        error_code=None,
        error_message=None,
        created_at=user.created_at,
    )

    async with session_factory() as session:
        async with session.begin():
            res_req1, res_items1, created1 = await download_repo.create_request(
                session, req1, [item1]
            )
            assert created1 is True
            assert res_req1.id == req_id1
            assert len(res_items1) == 1

    # Second insert with same telegram_update_id returns existing
    req_id2 = new_id()
    item_id2 = new_id()
    req2 = DownloadRequest(
        id=req_id2,
        user_id=user.id,
        chat_id=None,
        telegram_update_id=update_id,
        telegram_message_id=1001,
        status=DownloadRequestStatus.RECEIVED,
        requested_action=DownloadAction.AUTO,
        raw_input="https://example.com/v1",
        item_count=1,
        completed_count=0,
        failed_count=0,
        cancelled_count=0,
        created_at=user.created_at,
    )
    item2 = DownloadRequestItem(
        id=item_id2,
        request_id=req_id2,
        source_id=None,
        position=1,
        action=DownloadAction.AUTO,
        status=DownloadItemStatus.RECEIVED,
        original_url="https://example.com/v1",
        normalized_url=None,
        url_hash="a" * 64,
        external_id=None,
        options={},
        error_code=None,
        error_message=None,
        created_at=user.created_at,
    )

    async with session_factory() as session:
        async with session.begin():
            res_req2, res_items2, created2 = await download_repo.create_request(
                session, req2, [item2]
            )
            assert created2 is False
            assert res_req2.id == req_id1  # returned existing request id!
            assert len(res_items2) == 1
            assert res_items2[0].id == item_id1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cancellation_and_aggregate_persistence(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_repo = UserRepositoryImpl()
    download_repo = DownloadRepositoryImpl()

    async with session_factory() as session:
        async with session.begin():
            user = await user_repo.create_user(session, display_name="Test Cancel User")

    req_id = new_id()
    item1_id = new_id()
    item2_id = new_id()

    req = DownloadRequest(
        id=req_id,
        user_id=user.id,
        chat_id=None,
        telegram_update_id=None,
        telegram_message_id=None,
        status=DownloadRequestStatus.QUEUED,
        requested_action=DownloadAction.AUTO,
        raw_input="https://example.com/1 https://example.com/2",
        item_count=2,
        completed_count=0,
        failed_count=0,
        cancelled_count=0,
        created_at=user.created_at,
    )
    items = [
        DownloadRequestItem(
            id=item1_id,
            request_id=req_id,
            source_id=None,
            position=1,
            action=DownloadAction.AUTO,
            status=DownloadItemStatus.COMPLETED,  # already completed
            original_url="https://example.com/1",
            normalized_url=None,
            url_hash="b" * 64,
            external_id=None,
            options={},
            error_code=None,
            error_message=None,
            created_at=user.created_at,
        ),
        DownloadRequestItem(
            id=item2_id,
            request_id=req_id,
            source_id=None,
            position=2,
            action=DownloadAction.AUTO,
            status=DownloadItemStatus.QUEUED,  # still queued
            original_url="https://example.com/2",
            normalized_url=None,
            url_hash="c" * 64,
            external_id=None,
            options={},
            error_code=None,
            error_message=None,
            created_at=user.created_at,
        ),
    ]

    async with session_factory() as session:
        async with session.begin():
            await download_repo.create_request(session, req, items)

        async with session.begin():
            # Cancel request
            agg = await download_repo.cancel_request(session, req_id, user.created_at)
            assert agg is not None
            assert agg.request.status == DownloadRequestStatus.CANCELLED
            assert agg.request.cancelled_at is not None

            # Completed item remains COMPLETED, queued item becomes CANCELLED
            item_map = {it.id: it for it in agg.items}
            assert item_map[item1_id].status == DownloadItemStatus.COMPLETED
            assert item_map[item2_id].status == DownloadItemStatus.CANCELLED
