"""Queued reports with real PostgreSQL and a private Telegram test transport."""

from __future__ import annotations

import json
from collections.abc import Generator
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select, text

from mybots.activity import links, totals
from mybots.config import load_settings
from mybots.db.models.jobs import JobRow
from mybots.journal import journal
from mybots.telegram.models import parse_update
from tests.e2e import test_telegram_pipeline as telegram
from tests.e2e.test_channels import answer, message
from tests.e2e.test_telegram_only import TelegramOnly, submitted
from tests.integration.test_media_pipeline_e2e import PNG

bot_pipeline = telegram.bot_pipeline
pytestmark = pytest.mark.integration


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> Generator[int]:
    uid = uuid4().int % 10**10 + 10000
    monkeypatch.setenv("APP_TELEGRAM_ONLY", "true")
    monkeypatch.setenv("TELEGRAM_OWNER_ID", str(uid))
    load_settings.cache_clear()
    yield uid
    load_settings.cache_clear()


async def enqueue(app: telegram.BotPipeline, owner: int, body: str) -> None:
    update = await message(app, owner, body)
    async with app.sessions.begin() as db:
        job = await db.scalar(
            select(JobRow).where(JobRow.idempotency_key == f"telegram_response:default:{update}")
        )
        assert job is not None
        assert job.payload["report_update"] == update and job.payload["text"] == "Отчёт MyBots"
        assert job.queue_name == ("default" if body.endswith(("csv", "txt")) else "commands")
        job.queue_name = app.queue


async def test_reports_end_to_end(
    bot_pipeline: telegram.BotPipelineFactory,
    owner: int,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = TelegramOnly()
    app = bot_pipeline(
        lambda _: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG), fake
    )
    who = owner + 1
    logs = tmp_path / "logs"
    with journal(logs):
        await message(app, who, "/help omit_this")
        rid = await submitted(
            app, who, "https://media.example/a.png?token=omit_this https://media.example/b.png"
        )
        await app.download_all(rid)
        await app.queue_delivery(rid)
        await app.send_one()
        async with app.sessions() as db:
            total = (await totals(db, who, False))[0]
            assert total[1:] == ["1", "1", "2", "2", "2", str(len(PNG) * 2), "0"]
        for body, part in [
            ("/logs", "Последние действия"),
            (f"/logs {who}", "media.example"),
            ("/stats", "за всё время"),
            ("/stats 24h", "последние 24 часа"),
            ("/errors", "Последние ошибки"),
            (f"/user {who}", "файлов 2"),
        ]:
            await enqueue(app, owner, body)
            await app.send_one()
            method, data = fake.calls[-1]
            assert method == "sendMessage"
            payload = json.loads(data)
            assert payload["protect_content"] and payload["chat_id"] == owner
            assert part in payload["text"] and "omit_this" not in payload["text"]
            if body == f"/logs {who}":
                assert (
                    '<b>Источник (сайт)</b> → <a href="https://media.example/">https://media.example/</a>'
                    in payload["text"]
                )
        for body, part in [
            (f"/logs {who} csv", f";{who};"),
            (f"/logs {who} txt", "/help"),
            ("/stats 24h txt", "последние 24 часа"),
            ("/stats csv", ";Байты;"),
            ("/errors csv", ";Ошибка;"),
            (f"/user {who} csv", f";{who};Всего;1;1;2;2;2;"),
        ]:
            await enqueue(app, owner, body)
            await app.send_one()
            method, data = fake.calls[-1]
            assert method == "sendDocument"
            assert part.encode() in data and b"omit_this" not in data and b"protect_content" in data
            if body.endswith("csv"):
                assert b"\xef\xbb\xbf" in data
            if body.startswith("/logs"):
                assert b"https://media.example/" in data
                assert "Источник (сайт)".encode() in data
                assert f";{owner};".encode() not in data
        async with app.sessions.begin() as db:
            await db.execute(
                text(
                    "UPDATE downloads.requests SET created_at=now()-interval '25 hours' WHERE id=:rid"
                ),
                {"rid": rid},
            )
            assert (await totals(db, who, True))[0][2] == "0"
            assert (await totals(db, who, False))[0][2] == "1"
    downloads = (logs / "downloads.log").read_text(encoding="utf-8")
    commands = (logs / "commands.log").read_text(encoding="utf-8")
    assert (logs / "errors.log").stat().st_size == 0
    assert "omit_this" not in downloads + commands
    assert "/help" in commands and "отправлено" not in commands
    assert downloads.count("отправлено") == 2 and "media.example" in downloads
    assert str(who) in downloads and f"{len(PNG)} Б" in downloads
    assert "[downloads]" in capsys.readouterr().out


async def test_failed_link_is_not_successful_delivery(
    bot_pipeline: telegram.BotPipelineFactory, owner: int, tmp_path: Path
) -> None:
    fake = TelegramOnly()
    app = bot_pipeline(lambda _: httpx.Response(404), fake)
    folder = tmp_path / "logs"
    with journal(folder):
        rid = await submitted(app, owner, "https://media.example/missing.png")
        await app.download_all(rid)
        await app.queue_delivery(rid)
        await app.send_one()
        async with app.sessions() as db:
            events = await links(db, owner, 10, errors=True)
            assert len(events) == 1 and events[0].error and events[0].files == 0
            assert (await totals(db, owner, False))[0][4:] == ["0", "0", "0", "1"]
        await enqueue(app, owner, "/errors")
        await app.send_one()
        assert events[0].error in json.loads(fake.calls[-1][1])["text"]
    assert events[0].error in (folder / "errors.log").read_text(encoding="utf-8")
    assert "отправлено" not in (folder / "downloads.log").read_text(encoding="utf-8")


async def test_only_current_owner_in_private(
    bot_pipeline: telegram.BotPipelineFactory, owner: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = TelegramOnly()
    app = bot_pipeline(lambda _: httpx.Response(404), fake)
    for cmd in ["/stats", "/errors txt", "/logs csv"]:
        assert "прав" in await answer(app, await message(app, owner + 1, cmd))
    for cmd in ["/stats 2d", "/logs 0", "/logs abc", "/user 99999999999999999999", "/errors 24h"]:
        assert "Примеры" in await answer(app, await message(app, owner, cmd))
    uid = uuid4().int % 10**11
    await app.router.handle(
        parse_update(
            {
                "update_id": uid,
                "message": {
                    "message_id": 10,
                    "chat": {"id": -100, "type": "supergroup"},
                    "from": {"id": owner, "first_name": "Test"},
                    "text": "/logs csv",
                },
            }
        )
    )
    async with app.sessions() as db:
        assert not await db.scalar(
            select(JobRow).where(JobRow.idempotency_key == f"telegram_response:default:{uid}")
        )
    await enqueue(app, owner, "/logs csv")
    monkeypatch.setenv("TELEGRAM_OWNER_ID", str(owner + 1))
    load_settings.cache_clear()
    await app.send_one()
    assert fake.count("sendDocument") == 0 and fake.count("sendMessage") == 0
