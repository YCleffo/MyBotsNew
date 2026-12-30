"""Personal Telegram gallery, local replay and document mode."""

from __future__ import annotations

from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select

from mybots.db.models.delivery import DeliveryRow
from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.jobs import JobRow
from mybots.db.models.media import MediaAssetRow, MediaItemRow
from mybots.sources.access.repository import AuthProfileRepository
from tests.e2e import test_telegram_pipeline as telegram
from tests.e2e.test_channels import Channels, answer, message
from tests.integration.test_media_pipeline_e2e import PNG

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
bot_pipeline = telegram.bot_pipeline


@pytest.fixture
def gallery_app(bot_pipeline: telegram.BotPipelineFactory) -> telegram.BotPipeline:
    return bot_pipeline(
        lambda _: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG),
        Channels(),
    )


async def _download(
    app: telegram.BotPipeline, owner: int, command: str = ""
) -> tuple[DeliveryRow, UUID]:
    url = f"https://media.example/{uuid4().hex}.png"
    uid = await message(app, owner, f"{command} {url}".strip())
    async with app.sessions() as session:
        request_id = (
            await session.execute(
                select(DownloadRequestRow.id).where(DownloadRequestRow.telegram_update_id == uid)
            )
        ).scalar_one()
    await app.download_all(request_id)
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    delivery, items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "sent" and job.status == "succeeded"
    assert len(items) == 1 and items[0].status == "sent"
    return delivery, items[0].asset_id


async def test_gallery_filters_and_escapes_titles(gallery_app: telegram.BotPipeline) -> None:
    app = gallery_app
    owner = uuid4().int % 10_000_000_000 + 10000
    _, first = await _download(app, owner)
    _, second = await _download(app, owner)
    async with app.sessions.begin() as session:
        asset = await session.get_one(MediaAssetRow, first)
        media = await session.get_one(MediaItemRow, asset.media_item_id)
        media.title = "Northern <Lights> & Snow"
    first_key, second_key = f"/get_{first.hex[-12:]}", f"/get_{second.hex[-12:]}"
    listing = await answer(app, await message(app, owner, "/gallery"))
    assert listing.index(second_key) < listing.index(first_key)
    filtered = await answer(app, await message(app, owner, "/gallery NORTHERN"))
    assert first_key in filtered and second_key not in filtered
    assert "Northern &lt;Lights&gt; &amp; Snow" in filtered
    by_source = await answer(app, await message(app, owner, "/gallery GENERIC_WEB"))
    assert first_key in by_source and second_key in by_source
    assert "Совпадений нет" in await answer(app, await message(app, owner, "/gallery %"))


async def test_gallery_replay_reuses_asset_without_download_or_mirror(
    gallery_app: telegram.BotPipeline,
) -> None:
    app = gallery_app
    owner = uuid4().int % 10_000_000_000 + 10000
    original, asset = await _download(app, owner)
    assert "выключена" in await answer(app, await message(app, owner, "/bind web @a_public"))
    assert "Включена" in await answer(app, await message(app, owner, "/mirroron web"))
    source_calls = app.calls.copy()
    key = f"/get_{asset.hex[-12:]}"
    assert key in await answer(app, await message(app, owner, "/gallery"))
    uid = await message(app, owner, key)
    async with app.sessions.begin() as session:
        replay = (
            await session.execute(
                select(DeliveryRow).where(DeliveryRow.idempotency_key == f"gallery:{uid}")
            )
        ).scalar_one()
        assert replay.status == "queued" and replay.job_id is not None
        assert replay.telegram_chat_id == owner and replay.user_id == original.user_id
        assert replay.download_request_id is None
        job = await session.get_one(JobRow, replay.job_id)
        job.queue_name = app.queue
    await app.send_one()
    saved, items, job = await app.delivery_rows(replay.id)
    assert saved.status == "sent" and job.status == "succeeded"
    assert [item.asset_id for item in items if item.status == "sent"] == [asset]
    assert 'Источник: <a href="https://media.example/' in (items[0].caption or "")
    assert app.fake.count("sendPhoto") == 2 and app.fake.count("copyMessages") == 0
    assert (await answer(app, await message(app, owner, "/gallery"))).count(key) == 1
    assert app.calls == source_calls
    async with app.sessions() as session:
        assert (
            await session.scalar(
                select(DeliveryRow.id).where(
                    DeliveryRow.user_id == original.user_id, DeliveryRow.target_kind == "mirror"
                )
            )
            is None
        )
        assert (
            await session.scalar(
                select(DownloadRequestRow.id).where(DownloadRequestRow.telegram_update_id == uid)
            )
            is None
        )


@pytest.mark.parametrize("case", ["other_user", "operator_auth", "missing"])
async def test_gallery_denies_unavailable_files_even_with_known_code(
    gallery_app: telegram.BotPipeline, case: str
) -> None:
    app = gallery_app
    owner = uuid4().int % 10_000_000_000 + 10000
    original, asset = await _download(app, owner)
    if case == "operator_auth":
        async with app.sessions.begin() as session:
            item = await session.scalar(
                select(DownloadRequestItemRow).where(
                    DownloadRequestItemRow.request_id == original.download_request_id
                )
            )
            assert item is not None
            item.options = {**item.options, "operator_auth": True}
    elif case == "missing":
        async with app.sessions.begin() as session:
            row = await session.get_one(MediaAssetRow, asset)
            row.state = "missing"
    viewer = owner + 1 if case == "other_user" else owner
    source_calls = app.calls.copy()
    assert "нет файлов" in await answer(app, await message(app, viewer, "/gallery"))
    uid = await message(app, viewer, f"/get_{asset.hex[-12:]}")
    assert "Файл недоступен" in await answer(app, uid)
    async with app.sessions() as session:
        assert (
            await session.scalar(
                select(DeliveryRow.id).where(DeliveryRow.idempotency_key == f"gallery:{uid}")
            )
            is None
        )
    assert app.calls == source_calls and app.fake.count("sendPhoto") == 1


async def test_file_mode_is_personal_and_file_command_is_one_shot(
    gallery_app: telegram.BotPipeline,
) -> None:
    app = gallery_app
    owner = uuid4().int % 10_000_000_000 + 10000
    assert "файлами" in await answer(app, await message(app, owner, "/fileon"))
    assert (await _download(app, owner))[0].kind == "document"
    assert (await _download(app, owner + 1))[0].kind == "photo"
    assert "как медиа" in await answer(app, await message(app, owner, "/fileoff"))
    assert (await _download(app, owner, "/file"))[0].kind == "document"
    assert (await _download(app, owner))[0].kind == "photo"
    assert [name for name, _ in app.fake.calls if name in {"sendDocument", "sendPhoto"}] == [
        "sendDocument",
        "sendPhoto",
        "sendDocument",
        "sendPhoto",
    ]


async def test_private_account_keys_queue_and_only_selected_cancellation(
    gallery_app: telegram.BotPipeline,
) -> None:
    app = gallery_app
    owner = uuid4().int % 10_000_000_000 + 10000
    account = await answer(app, await message(app, owner, "/me"))
    uid1 = await message(app, owner, "https://media.example/first.png")
    uid2 = await message(app, owner, "https://media.example/second.png")
    async with app.sessions.begin() as session:
        first, second = [
            (
                await session.execute(
                    select(DownloadRequestRow).where(
                        DownloadRequestRow.telegram_update_id == update
                    )
                )
            ).scalar_one()
            for update in (uid1, uid2)
        ]
        assert str(first.user_id) in account
        assert not await app.handler.auth_allowed(session, first.id, "instagram")
        app.handler.allowed_users_by_source = {"instagram": frozenset({first.user_id})}
        assert await app.handler.auth_allowed(session, first.id, "instagram")
        assert not await app.handler.auth_allowed(session, first.id, "youtube")
        await AuthProfileRepository().extend_source_cooldown(session, "generic_web", 25)
    sources = await answer(app, await message(app, owner, "/sources"))
    assert "generic_web" in sources and "пауза до" in sources
    short = str(first.id)[-8:]
    queue = await answer(app, await message(app, owner, "/queue"))
    assert f"/cancel_{short}" in queue and str(second.id)[-8:] in queue
    assert "несколько" in await answer(app, await message(app, owner, "/cancel"))
    await message(app, owner, f"/cancel_{short}")
    async with app.sessions() as session:
        assert (await session.get_one(DownloadRequestRow, first.id)).status == "cancelled"
        assert (await session.get_one(DownloadRequestRow, second.id)).status == "queued"
