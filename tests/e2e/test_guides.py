"""Role-specific Telegram documents with real PostgreSQL and a test Bot API."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from mybots.access.repository import ROLE_ADMIN
from mybots.config import load_settings
from mybots.db.models.core import TelegramIdentityRow
from mybots.db.models.jobs import JobRow
from mybots.db.repositories.access import AccessRepositoryImpl
from mybots.telegram import commands
from tests.e2e import test_telegram_pipeline as telegram
from tests.e2e.test_channels import answer, message
from tests.e2e.test_telegram_only import TelegramOnly

bot_pipeline = telegram.bot_pipeline
pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def settings() -> Iterator[None]:
    load_settings.cache_clear()
    yield
    load_settings.cache_clear()


@pytest.mark.parametrize(
    "role,command,filename",
    [
        ("user", "/guide", "MyBots.txt"),
        ("admin", "/guide", "MyBots-Admin.txt"),
        ("owner", "/guide_md", "MyBots-Owner.md"),
        ("owner", "/guide", "MyBots-Owner.txt"),
        ("admin", "/guide_md user", "MyBots.md"),
        ("owner", "/guide user", "MyBots.txt"),
        ("demoted", "/guide_md", "MyBots.md"),
        ("full", "/guide library", "MyBots-Library.txt"),
        ("full", "/guide_md library", "MyBots-Library.md"),
    ],
)
async def test_private_guide_document(
    bot_pipeline: telegram.BotPipelineFactory,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    command: str,
    filename: str,
) -> None:
    uid = uuid4().int % 10**10 + 10000
    monkeypatch.setenv("APP_TELEGRAM_ONLY", str(role != "full"))
    monkeypatch.setenv("TELEGRAM_OWNER_ID", str(uid if role == "owner" else uid + 1))
    fake = TelegramOnly()
    app = bot_pipeline(lambda _: httpx.Response(404), fake)
    await message(app, uid, "/start")
    access = AccessRepositoryImpl()
    async with app.sessions.begin() as db:
        user = await db.scalar(
            select(TelegramIdentityRow.user_id).where(TelegramIdentityRow.telegram_user_id == uid)
        )
        assert user is not None
        if role in ("admin", "demoted"):
            await access.assign_role(db, user, ROLE_ADMIN)
    update = await message(app, uid, command)
    async with app.sessions.begin() as db:
        if role == "demoted":
            await access.remove_role(db, user, ROLE_ADMIN)
        job = await db.scalar(
            select(JobRow).where(JobRow.idempotency_key == f"telegram_response:default:{update}")
        )
        assert job is not None
        job.queue_name = app.queue
    await app.send_one()
    assert fake.count("sendDocument") == 1 and fake.count("sendMessage") == 0
    body = next(b for m, b in fake.calls if m == "sendDocument")
    assert f'filename="{filename}"'.encode() in body
    assert Path(commands.__file__).with_name(filename).read_bytes() in body
    assert f'name="chat_id"\r\n\r\n{uid}\r\n'.encode() in body
    if filename in {"MyBots.md", "MyBots.txt"}:
        assert b"/admin" not in body and b"/logs" not in body and b"/pc_" not in body


async def test_guide_topics_cannot_select_role_or_disabled_features(
    bot_pipeline: telegram.BotPipelineFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid = uuid4().int % 10**10 + 10000
    monkeypatch.setenv("APP_TELEGRAM_ONLY", "true")
    monkeypatch.setenv("TELEGRAM_OWNER_ID", str(uid + 1))
    app = bot_pipeline(lambda _: httpx.Response(404), TelegramOnly())
    for cmd in ("/guide admin", "/guide_md owner", "/guide library", "/help"):
        body = await answer(app, await message(app, uid, cmd))
        assert "/guide" in body and "library" not in body and "/admin" not in body
