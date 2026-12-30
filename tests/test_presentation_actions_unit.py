"""Unit tests for ResultPresentationBuilder, dynamic source labels, and Telegram actions."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.core.presentation import (
    ResultAsset,
    ResultPresentationBuilder,
    source_label_fallback,
)
from mybots.db.models.media import MediaItemRow
from mybots.db.models.telegram import TelegramActionTokenRow
from mybots.telegram.models import (
    TelegramCallbackQuery,
    TelegramChat,
    TelegramMessage,
    TelegramUpdate,
    TelegramUser,
)
from mybots.telegram.router import TelegramUpdateRouter


def test_source_label_fallback_dynamic() -> None:
    # Known with title
    assert source_label_fallback("youtube", "YouTube Official") == "YouTube Official"
    # New platform with title
    assert source_label_fallback("rumble", "Rumble Video") == "Rumble Video"
    # New platform without title
    assert source_label_fallback("rumble", None) == "Rumble"
    assert source_label_fallback("super_cool_service", "") == "Super Cool Service"


def test_result_presentation_builder_dynamic_and_actions() -> None:
    req_id = uuid.uuid4()
    asset1 = ResultAsset(
        asset_id=uuid.uuid4(),
        media_kind="video",
        asset_role="original",
        mime_type="video/mp4",
        size_bytes=1000,
        duration_ms=60000,
        filename="video.mp4",
        position=0,
    )

    presentation = ResultPresentationBuilder.build(
        request_id=req_id,
        source_key="new_tube",
        source_title="New Tube Service",
        original_url="https://newtube.example/watch?v=123",
        title="Epic Video Title",
        description="Line 1\n\nLine 2 with   spaces",
        assets=[asset1],
    )

    assert presentation.source_label == "New Tube Service"
    # Action buttons
    action_keys = [a.key for a in presentation.available_actions]
    assert "description" in action_keys
    assert "audio" in action_keys

    # HTML caption formatting
    caption, truncated = presentation.build_telegram_html_caption()
    assert '<a href="https://newtube.example/watch?v=123">New Tube Service</a>' in caption
    assert "Epic Video Title" in caption
    assert "Line 1 Line 2 with spaces" in caption
    assert truncated is False


def test_result_presentation_long_description_truncation() -> None:
    req_id = uuid.uuid4()
    long_desc = "Word " * 500  # 2500 chars, exceeds Telegram 1024 limit

    presentation = ResultPresentationBuilder.build(
        request_id=req_id,
        source_key="youtube",
        source_title="YouTube",
        original_url="https://youtu.be/abc",
        title="Short Title",
        description=long_desc,
    )

    caption, truncated = presentation.build_telegram_html_caption(max_caption_length=1000)
    assert truncated is True
    assert len(caption) <= 1024
    # Full description remains safely preserved on the presentation entity
    assert presentation.description == long_desc


def test_html_caption_preserves_visible_limit_and_original_url() -> None:
    title = "Кино 🎬 & рисование"
    description = 'цитата " & > <'
    presentation = ResultPresentationBuilder.build(
        request_id=uuid.uuid4(),
        source_key="instagram",
        source_title="IG & фото",
        original_url="https://www.instagram.com/p/Example/?a=1&b=2",
        canonical_url="https://www.instagram.com/p/Example/",
        title=title,
        description=description,
    )
    limit = len(f"Источник: IG & фото {title} {description}")
    caption, truncated = presentation.build_telegram_html_caption(max_caption_length=limit)
    assert not truncated
    assert 'href="https://www.instagram.com/p/Example/?a=1&amp;b=2"' in caption
    assert "🎬 &amp; рисование" in caption
    assert "&quot; &amp; &gt; &lt;" in caption


@pytest.mark.asyncio
async def test_telegram_callback_router_answers_immediately() -> None:
    gateway = AsyncMock()
    service = AsyncMock()
    jobs = AsyncMock()
    router = TelegramUpdateRouter(
        session_factory=AsyncMock(),
        gateway=gateway,
        download_service=service,
        job_service=jobs,
    )

    cb = TelegramCallbackQuery(
        id="cb_123",
        from_user=TelegramUser(id=999, is_bot=False, first_name="Alice"),
        message=None,
        data="invalid_format",
    )

    session = AsyncMock(spec=AsyncSession)
    update = TelegramUpdate(update_id=1, message=None, raw={}, callback_query=cb)
    await router.handle_callback_query(session, update, cb)

    # Immediately answers query
    gateway.answer_callback_query.assert_awaited_once_with("cb_123")


@pytest.mark.asyncio
async def test_telegram_callback_router_expired_or_unknown_token() -> None:
    gateway = AsyncMock()
    service = AsyncMock()
    jobs = AsyncMock()
    router = TelegramUpdateRouter(
        session_factory=AsyncMock(),
        gateway=gateway,
        download_service=service,
        job_service=jobs,
    )

    cb = TelegramCallbackQuery(
        id="cb_1",
        from_user=TelegramUser(id=999, is_bot=False, first_name="Alice"),
        data="act:unknown_tok",
        message=TelegramMessage(
            message_id=50,
            chat=TelegramChat(id=999, type="private"),
            from_user=TelegramUser(id=999, is_bot=False, first_name="Alice"),
        ),
    )

    session = AsyncMock(spec=AsyncSession)
    exec_result = MagicMock()
    exec_result.scalar_one_or_none.return_value = None
    session.execute.return_value = exec_result

    update = TelegramUpdate(update_id=1, message=None, raw={}, callback_query=cb)
    await router.handle_callback_query(session, update, cb)

    gateway.answer_callback_query.assert_awaited_once_with("cb_1")
    gateway.send_message.assert_awaited_once_with(
        999,
        "Это действие устарело или не существует.",
        reply_to_message_id=50,
    )


@pytest.mark.asyncio
async def test_telegram_callback_router_wrong_owner_rejected() -> None:
    gateway = AsyncMock()
    service = AsyncMock()
    jobs = AsyncMock()
    router = TelegramUpdateRouter(
        session_factory=AsyncMock(),
        gateway=gateway,
        download_service=service,
        job_service=jobs,
    )

    cb = TelegramCallbackQuery(
        id="cb_1",
        from_user=TelegramUser(id=888, is_bot=False, first_name="Bob"),  # Intruder
        data="act:valid_tok",
        message=TelegramMessage(
            message_id=50,
            chat=TelegramChat(id=999, type="private"),
            from_user=TelegramUser(id=888, is_bot=False, first_name="Bob"),
        ),
    )

    token_row = TelegramActionTokenRow(
        id=uuid.uuid4(),
        token="valid_tok",
        action_kind="description",
        telegram_user_id=999,  # Belongs to Alice
        chat_id=999,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )

    session = AsyncMock(spec=AsyncSession)
    exec_result = MagicMock()
    exec_result.scalar_one_or_none.return_value = token_row
    session.execute.return_value = exec_result

    update = TelegramUpdate(update_id=1, message=None, raw={}, callback_query=cb)
    await router.handle_callback_query(session, update, cb)

    gateway.send_message.assert_awaited_once_with(
        999,
        "Действие доступно только пользователю, запросившему файл.",
        reply_to_message_id=50,
    )


@pytest.mark.asyncio
async def test_telegram_callback_router_wrong_chat_rejected() -> None:
    gateway = AsyncMock()
    router = TelegramUpdateRouter(
        session_factory=AsyncMock(),
        gateway=gateway,
        download_service=AsyncMock(),
        job_service=AsyncMock(),
    )
    cb = TelegramCallbackQuery(
        id="cb_wrong_chat",
        from_user=TelegramUser(id=999, is_bot=False, first_name="Alice"),
        data="act:valid_tok",
        message=TelegramMessage(
            message_id=50,
            chat=TelegramChat(id=777, type="private"),
            from_user=TelegramUser(id=999, is_bot=False, first_name="Alice"),
        ),
    )
    token_row = TelegramActionTokenRow(
        id=uuid.uuid4(),
        token="valid_tok",
        action_kind="description",
        telegram_user_id=999,
        chat_id=999,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    session = AsyncMock(spec=AsyncSession)
    result = MagicMock()
    result.scalar_one_or_none.return_value = token_row
    session.execute.return_value = result

    await router.handle_callback_query(
        session, TelegramUpdate(update_id=2, message=None, raw={}, callback_query=cb), cb
    )

    gateway.send_message.assert_awaited_once_with(
        777,
        "Действие доступно только пользователю, запросившему файл.",
        reply_to_message_id=50,
    )


@pytest.mark.asyncio
async def test_telegram_callback_description_action_splits_safely() -> None:
    gateway = AsyncMock()
    service = AsyncMock()
    jobs = AsyncMock()
    router = TelegramUpdateRouter(
        session_factory=AsyncMock(),
        gateway=gateway,
        download_service=service,
        job_service=jobs,
    )

    item_id = uuid.uuid4()
    long_desc = "A" * 7000  # Longer than 4000 limit

    token_row = TelegramActionTokenRow(
        id=uuid.uuid4(),
        token="desc_tok",
        action_kind="description",
        telegram_user_id=999,
        chat_id=999,
        media_item_id=item_id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )

    item_row = MediaItemRow(
        id=item_id,
        source_id=uuid.uuid4(),
        kind="video",
        title="Title",
        description=long_desc,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    session = AsyncMock(spec=AsyncSession)
    exec_result = MagicMock()
    exec_result.scalar_one_or_none.return_value = token_row
    session.execute.return_value = exec_result
    session.get.return_value = item_row

    cb = TelegramCallbackQuery(
        id="cb_1",
        from_user=TelegramUser(id=999, is_bot=False, first_name="Alice"),
        data="act:desc_tok",
        message=TelegramMessage(
            message_id=50,
            chat=TelegramChat(id=999, type="private"),
            from_user=TelegramUser(id=999, is_bot=False, first_name="Alice"),
        ),
    )

    update = TelegramUpdate(update_id=1, message=None, raw={}, callback_query=cb)
    await router.handle_callback_query(session, update, cb)

    # Must be split into 2 chunks (4000 + 3000)
    assert gateway.send_message.await_count == 2
    calls = gateway.send_message.await_args_list
    assert len(cast(str, calls[0].args[1])) == 4000
    assert len(cast(str, calls[1].args[1])) == 3000


@pytest.mark.asyncio
async def test_telegram_callback_audio_action_enqueues_deduplicated_job() -> None:
    gateway = AsyncMock()
    service = AsyncMock()
    jobs = AsyncMock()
    derivation_id = uuid.uuid4()
    jobs.enqueue.side_effect = [(MagicMock(id=derivation_id), True), (MagicMock(), True)]
    router = TelegramUpdateRouter(
        session_factory=AsyncMock(),
        gateway=gateway,
        download_service=service,
        job_service=jobs,
    )

    item_id = uuid.uuid4()
    token_row = TelegramActionTokenRow(
        id=uuid.uuid4(),
        token="audio_tok",
        action_kind="audio",
        user_id=uuid.uuid4(),
        telegram_user_id=999,
        chat_id=999,
        media_item_id=item_id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )

    session = AsyncMock(spec=AsyncSession)
    exec_token_result = MagicMock()
    exec_token_result.scalar_one_or_none.return_value = token_row

    exec_audio_result = MagicMock()
    exec_audio_scalars = MagicMock()
    exec_audio_scalars.first.return_value = None  # No pre-existing audio derivative
    exec_audio_result.scalars.return_value = exec_audio_scalars

    access_result = MagicMock()
    access_result.mappings.return_value.one_or_none.return_value = {
        "telegram_user_id": 999,
        "username": "alice",
        "name": "Alice",
        "admin": False,
        "approved": True,
        "interface": {},
        "send_as_document_by_default": False,
        "maintenance": False,
        "approval_required": False,
        "audio_archive": True,
        "log_level": 2,
        "vault": False,
        "unlocked": False,
    }
    session.execute.side_effect = [exec_token_result, access_result, exec_audio_result]

    cb = TelegramCallbackQuery(
        id="cb_audio",
        from_user=TelegramUser(id=999, is_bot=False, first_name="Alice"),
        data="act:audio_tok",
        message=TelegramMessage(
            message_id=50,
            chat=TelegramChat(id=999, type="private"),
            from_user=TelegramUser(id=999, is_bot=False, first_name="Alice"),
        ),
    )

    update = TelegramUpdate(update_id=1, message=None, raw={}, callback_query=cb)
    await router.handle_callback_query(session, update, cb)

    # Enqueued durable job with dedupe_key to prevent double-click stampede
    assert jobs.enqueue.await_count == 2
    derivation_call, delivery_call = jobs.enqueue.await_args_list
    assert derivation_call.args[1] == "audio_derivation"
    assert derivation_call.kwargs["dedupe_key"] == f"audio:{item_id}:standard"
    assert delivery_call.args[1] == "audio_send"
    assert delivery_call.kwargs["depends_on_job_ids"] == [derivation_id]
    assert derivation_call.kwargs["owner_user_id"] == token_row.user_id
    assert delivery_call.kwargs["owner_user_id"] == token_row.user_id
