"""Text-only Community posts and request-scoped asset selection in the delivery pipeline."""

from __future__ import annotations

import asyncio
import html
import io
import json
from uuid import uuid4

import httpx
import pytest

from tests import test_youtube_community_unit as community
from tests.e2e import test_telegram_pipeline as telegram
from tests.integration.test_media_pipeline_e2e import PNG

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
bot_pipeline = telegram.bot_pipeline


async def test_text_only_post_survives_telegram_retry_without_downloading_assets(
    bot_pipeline: telegram.BotPipelineFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = telegram.FakeTelegram()
    fake.failures["sendMessage"] = [429]
    app = bot_pipeline(lambda _: httpx.Response(404), fake)
    # Keep the normal inbox, request, acquisition and delivery machinery. Use the
    # YouTube adapter backed by an in-memory public Community page for resolution.
    text = f"Объявление <канала> & новости {uuid4().hex}"
    resolver = community.adapter(community.page(text=text))
    monkeypatch.setattr(app.adapter, "resolve", resolver.resolve)
    request_id = await app.accept(community.POST)
    await app.download_all(request_id)
    rows = await app.rows(request_id)
    assert rows["request"].status == "completed"
    assert rows["items"][0].options["selected_assets"] == []
    assert rows["assets"] == [] and not app.calls
    [post] = rows["media"]
    assert post.metadata_["text_only"] is True
    assert post.description == text + "\n<&> }"

    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    pending, items, job = await app.delivery_rows(delivery_id)
    assert pending.status != "sent" and job.status == "retry_wait"
    expected = (
        f'Источник: <a href="{community.POST}">Generic Web</a>\n{html.escape(post.description)}'
    )
    assert items == [] and job.payload["text"] == expected
    await app.retry_now(job.id)
    await app.send_one()
    delivered, items, finished = await app.delivery_rows(delivery_id)
    assert delivered.status == "sent" and delivered.telegram_message_id is not None
    assert finished.status == "succeeded" and finished.id == job.id
    assert delivered.download_request_id == request_id and not items
    sends = [(method, body) for method, body in fake.calls if method.startswith("send")]
    assert [name for name, _ in sends] == ["sendMessage", "sendMessage"]
    assert sends[0][1] == sends[1][1]
    payload = json.loads(sends[-1][1])
    assert payload["text"] == expected
    assert payload["chat_id"] == 777 and payload["reply_parameters"]["message_id"] == 42
    assert payload["parse_mode"] == "HTML" and not app.calls


async def test_only_assets_selected_for_this_request_are_delivered(
    bot_pipeline: telegram.BotPipelineFactory,
) -> None:
    fake = telegram.FakeTelegram()
    app = bot_pipeline(
        lambda _: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG), fake
    )
    request_id = await app.accept(f"/image https://media.example/{uuid4().hex}.png")
    await app.download_all(request_id)
    rows = await app.rows(request_id)
    [original] = rows["assets"]
    assert rows["items"][0].options["selected_assets"] == [str(original.id)]

    # Another request creates a variant of the same media kind before reconciliation.
    key = f"assets/{original.media_item_id}/alternate.png"
    stored = await asyncio.to_thread(app.storage.write_stream, io.BytesIO(PNG), key)
    async with app.sessions.begin() as session:
        other = await app.media.repository.reserve_asset(
            session, original.media_item_id, "another-image", key, "original", "original", "image"
        )
        await app.media.repository.mark_asset_available(
            session,
            other.id,
            size_bytes=stored.size_bytes,
            sha256=stored.sha256,
            mime_type="image/png",
        )
    assert other.id != original.id
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    delivery, items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "sent" and job.status == "succeeded"
    assert [item.asset_id for item in items] == [original.id]
    assert fake.count("sendPhoto") == 1 and fake.count("sendMediaGroup") == 0
