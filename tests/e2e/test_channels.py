"""A user's download can only be copied into their own, explicitly enabled channel."""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from mybots.activity import operations
from mybots.db.models.delivery import DeliveryRow
from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.jobs import JobRow
from mybots.telegram.models import parse_update
from tests.e2e import test_telegram_pipeline as telegram
from tests.e2e.test_telegram_pipeline import BotPipeline, BotPipelineFactory, FakeTelegram
from tests.integration.test_media_pipeline_e2e import PNG

bot_pipeline = telegram.bot_pipeline
pytestmark = pytest.mark.integration


class Channels(FakeTelegram):
    can_post = True

    def respond(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        reply: object
        if method == "getChat":
            reply = {"id": -100123456789, "type": "channel", "title": "<public>"}
        elif method == "getChatMember":
            reply = {"status": "administrator", "can_post_messages": self.can_post}
        elif method == "copyMessages":
            reply = [{"message_id": x + 100} for x in json.loads(request.content)["message_ids"]]
        else:
            return super().respond(request)
        self.calls.append((method, request.content))
        return httpx.Response(200, json={"ok": True, "result": reply})


async def message(app: BotPipeline, owner: int, body: str) -> int:
    uid = uuid.uuid4().int % 1000000000000
    raw: dict[str, Any] = {
        "update_id": uid,
        "message": {
            "message_id": uid % 10000 + 1,
            "chat": {"id": owner, "type": "private"},
            "from": {"id": owner, "first_name": "Fixture", "is_bot": False},
            "text": body,
        },
    }
    await app.router.handle(parse_update(raw))
    await app.router.handle(parse_update(raw))
    return uid


async def answer(app: BotPipeline, uid: int) -> str:
    async with app.sessions() as session:
        job = await session.scalar(
            select(JobRow).where(JobRow.idempotency_key == f"telegram_response:default:{uid}")
        )
        assert job is not None
        return str(job.payload["text"])


@pytest.mark.parametrize("cancel", ["none", "disabled", "rights", "rebind", "authenticated"])
async def test_mirror_owner_consent_and_copy(bot_pipeline: BotPipelineFactory, cancel: str) -> None:
    fake = Channels()
    app = bot_pipeline(
        lambda _: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG), fake
    )
    owner = uuid.uuid4().int % 10000000000 + 10000
    fake.can_post = False
    assert "права" in await answer(app, await message(app, owner, "/bind web @a_public"))
    fake.can_post = True
    assert "выключена" in await answer(app, await message(app, owner, "/bind_web @a_public"))
    assert "&lt;public&gt;" in await answer(app, await message(app, owner, "/mirrors"))
    assert "Нет привязанных" in await answer(app, await message(app, owner + 1, "/mirrors"))
    assert "Включена" in await answer(app, await message(app, owner, "/mirroron web"))
    update = await message(
        app, owner, "https://media.example/one.png https://media.example/two.png"
    )
    async with app.sessions() as session:
        req = await session.scalar(
            select(DownloadRequestRow).where(DownloadRequestRow.telegram_update_id == update)
        )
        assert req is not None
    await app.download_all(req.id)
    if cancel == "authenticated":
        async with app.sessions.begin() as session:
            item = await session.scalar(
                select(DownloadRequestItemRow).where(DownloadRequestItemRow.request_id == req.id)
            )
            assert item
            item.options = {**item.options, "operator_auth": True}
    original = await app.queue_delivery(req.id)
    await app.send_one()
    saved, items, _ = await app.delivery_rows(original)
    assert saved.status == "sent" and len(items) == 2
    async with app.sessions.begin() as session:
        if cancel == "authenticated":
            assert (
                await session.scalar(
                    select(DeliveryRow).where(
                        DeliveryRow.target_kind == "mirror", DeliveryRow.user_id == saved.user_id
                    )
                )
                is None
            )
            return
        mirror = (
            await session.execute(
                select(DeliveryRow).where(
                    DeliveryRow.target_kind == "mirror", DeliveryRow.user_id == saved.user_id
                )
            )
        ).scalar_one()
        job = await session.get_one(JobRow, mirror.job_id)
        job.queue_name = app.queue
    if cancel == "disabled":
        await message(app, owner, "/mirroroff")
    if cancel == "rights":
        fake.can_post = False
    if cancel == "rebind":
        await message(app, owner, "/bind web @replacement")
        await message(app, owner, "/mirroron web")
    await app.send_one()
    saved, _, _ = await app.delivery_rows(mirror.id)
    if cancel == "none":
        assert saved.status == "sent" and fake.count("copyMessages") == 1
        body = json.loads(next(b for m, b in fake.calls if m == "copyMessages"))
        assert body["message_ids"] == [item.telegram_message_id for item in items]
        assert body["from_chat_id"] == owner and body["chat_id"] == -100123456789
        assert not body.get("remove_caption")
        async with app.sessions() as db:
            mirrors = await operations(db, owner, 5)
            assert len(mirrors) == 1 and mirrors[0].action == "зеркало"
            # Never assign one arbitrary link to a multi-source copy.
            assert not mirrors[0].url
        assert all("Источник:" in (item.caption or "") for item in items)
    else:
        assert saved.status == "cancelled" and fake.count("copyMessages") == 0
    assert "удалена" in await answer(app, await message(app, owner, "/unbind web"))
