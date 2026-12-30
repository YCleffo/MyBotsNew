"""Exercise the ASGI app, real PostgreSQL, storage and deterministic worker dispatch."""

from __future__ import annotations

import asyncio
import io
import os
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from zipfile import ZipFile

import httpx
import pytest
from PIL import Image
from sqlalchemy import text
from sqlalchemy.engine import make_url

from mybots.bootstrap import Runtime
from mybots.config import load_settings
from mybots.jobs.models import JobResourceClass
from mybots.jobs.scheduler import JobScheduler
from mybots.jobs.worker import JobWorker
from mybots.modules.api.app import create_app
from mybots.sources.backends.yt_dlp import YtDlpRunner
from mybots.sources.bookmarks import SERVICES
from mybots.sources.open_audio import OpenAudioBackend
from mybots.sources.public_video.catalog import Target
from mybots.sources.public_video.threads import Post, ThreadMedia, ThreadsReader
from mybots.telegram.client import TelegramBotApiClient
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.models import parse_update
from mybots.telegram.router import TelegramUpdateRouter
from mybots.workspace import assets, identity
from mybots.workspace.access import actor_for
from tests.test_auth_webapp_unit import TEST_BOT_TOKEN, create_signed_init_data
from tests.test_public_video import PUBLIC, PublicDNS

pytestmark = pytest.mark.integration
BASE = "https://mini.example"
HEADERS = {"Origin": BASE, "X-MyBots": "1"}


@pytest.fixture
async def runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Runtime]:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Requires disposable PostgreSQL")
    pg = make_url(url)
    for key, value in {
        "POSTGRES_HOST": pg.host,
        "POSTGRES_PORT": pg.port or 5432,
        "POSTGRES_USER": pg.username,
        "POSTGRES_PASSWORD": pg.password,
        "POSTGRES_DB": pg.database,
        "APP_ENV": "test",
        "TELEGRAM_BOT_TOKEN": TEST_BOT_TOKEN,
        "TELEGRAM_OWNER_ID": (uuid4().int % 10**12) + 10**12,
        "TELEGRAM_BOT_API_BASE_URL": "http://127.0.0.1:1",
        "WEBAPP_ENABLED": "true",
        "WEBAPP_PUBLIC_URL": BASE,
        "WEBAPP_PUBLIC_ORIGIN": BASE,
        "WEBAPP_QUICK_TUNNEL": "false",
        "WEBAPP_LINK_SECRET": uuid4().hex,
        "WEBAPP_USER_QUOTA_BYTES": 1048576,
        "MEDIA_ROOT": tmp_path / "media",
        "MEDIA_TEMP_ROOT": tmp_path / "tmp",
        "SOURCE_AUTH_COOKIE_ROOT": tmp_path / "empty",
        "YANDEX_MUSIC_OAUTH_TOKEN": "",
        "YANDEX_MUSIC_COOKIES": "",
        "YANDEX_MUSIC_QUALITY": "lossless",
    }.items():
        monkeypatch.setenv(key, str(value or ""))

    async def manual(_self: object) -> None:
        return None

    monkeypatch.setattr(JobScheduler, "start", manual)
    monkeypatch.setattr(JobWorker, "start", manual)
    load_settings.cache_clear()
    instance = await Runtime.create()
    try:
        yield instance
    finally:
        await instance.close()
        load_settings.cache_clear()


def browser(rt: Runtime) -> httpx.AsyncClient:
    assert rt.workspace
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(rt.workspace)), base_url=BASE, headers=HEADERS
    )


async def login(client: httpx.AsyncClient, uid: int) -> UUID:
    data = create_signed_init_data(user_dict={"id": uid, "first_name": "Тест"})
    response = await client.post("/api/auth", json={"init_data": data})
    assert response.status_code == 200
    assert "Partitioned" in response.headers["set-cookie"]
    assert (await client.get("/api/me")).json()["telegram_id"] == uid
    return UUID(response.json()["id"])


async def upload(client: httpx.AsyncClient, data: bytes, name: str) -> str:
    start = await client.post("/api/uploads", json={"name": name, "size": len(data)})
    assert start.status_code == 200
    path = "/api/uploads/" + start.json()["id"]

    async def put(offset: int, chunk: bytes) -> httpx.Response:
        return await client.put(
            path,
            params={"offset": offset},
            content=chunk,
            headers={"Content-Type": "application/octet-stream"},
        )

    assert (await put(0, data[:4])).json()["received"] == 4
    assert (await put(0, data[:4])).status_code == 409
    assert (await client.get(path)).json()["received"] == 4
    final = await put(4, data[4:])
    assert final.status_code == 200
    return str(final.json()["asset"])


async def dispatch(rt: Runtime, uid: UUID, kind: str, *, failure: str | None = None) -> None:
    worker = rt.job_worker
    queue = uuid4().hex
    async with rt.session_factory.begin() as db:
        await db.execute(
            text("""UPDATE jobs.jobs SET queue_name=:q WHERE owner_user_id=:uid
         AND type=:kind AND status='pending'"""),
            {"q": queue, "uid": uid, "kind": kind},
        )
        claim = await worker.repository.claim_next_job(
            session=db,
            worker_id=worker.worker_id,
            lease_seconds=90,
            queue_name=queue,
            allowed_job_types=frozenset({kind}),
        )
    assert claim
    await worker.run_job(*claim)
    async with rt.session_factory() as db:
        job = await worker.repository.get_job(db, claim[0].id)
        if failure:
            assert job and job.status == "failed" and job.last_error_code == failure
        else:
            assert job and job.status == "succeeded", job.last_error_code if job else None


async def test_document_share_requires_download_even_on_edit(runtime: Runtime) -> None:
    owner = runtime.settings.telegram.owner_id
    assert owner
    async with browser(runtime) as client:
        await login(client, owner)
        aid = await upload(client, b"plain text fixture", "letter.txt")
        body = {"ids": [aid], "name": "Letter"}
        assert (await client.post("/api/shares", json=body)).status_code == 400
        assert (await client.get("/api/shares")).json() == []
        share = (await client.post("/api/shares", json={**body, "allow_download": True})).json()
        url = "/api/shares/" + share["id"]
        assert (await client.put(url, json={"name": "Preview only"})).status_code == 400
        old = {"token": share["url"].split("/")[-1]}
        assert (await client.post("/api/public", json=old)).status_code == 200
        media = f"/api/public/{share['id']}/{aid}?download=true"
        assert (await client.get(media)).content == b"plain text fixture"
        assert (await client.delete(url)).status_code == 200
        assert (await client.post("/api/public", json=old)).status_code == 404
        assert (await client.get(media)).status_code == 403


async def test_browser_library_shares_and_vault(runtime: Runtime) -> None:
    ws = runtime.workspace
    owner = runtime.settings.telegram.owner_id
    assert ws and owner
    async with browser(runtime) as client, browser(runtime) as other:
        uid = await login(client, owner)
        await login(other, owner + 1)
        assert (await other.get("/api/admin")).status_code == 403
        for route in (
            "admin",
            "admin/people",
            "channels",
            "queries",
            "collections",
            "usage",
            "shares",
            "queue",
        ):
            assert (await client.get("/api/" + route)).status_code == 200, route
        async with ws.sessions.begin() as db:
            actor = await actor_for(db, uid, owner)
            link = await identity.issue(db, actor, "browser", BASE)
        ticket = {"ticket": link.url.split("/")[-1]}
        async with browser(runtime) as second:
            assert (await second.post("/api/auth", json=ticket)).status_code == 200
            assert (await second.post("/api/auth", json=ticket)).status_code == 401
        folder = (
            await client.post("/api/collections", json={"kind": "folder", "title": "Фото"})
        ).json()["id"]
        buf = io.BytesIO()
        Image.new("RGB", (80, 60)).save(buf, format="PNG")
        data = buf.getvalue()
        aid = await upload(client, data, "фото.png")
        media = "/api/media/" + aid
        assert (await other.get(media)).status_code == 404
        assert (await client.get(media + "?thumb=true")).content.startswith(b"\xff\xd8")
        part = await client.get(media, headers={"Range": "bytes=0-7"})
        assert part.status_code == 206 and part.content == data[:8]
        archive = await client.post("/api/archive", json={"ids": [aid]})
        with ZipFile(io.BytesIO(archive.content)) as z:
            assert z.read("001 фото.png") == data

        async def change(op: str, **fields: object) -> None:
            response = await client.patch("/api/library", json={"ids": [aid], "op": op, **fields})
            assert response.status_code == 200, op

        await change("move", folder=folder)
        await change("favorite")
        await change("tags", tags=["лето"])
        await change("rename", title="Каникулы")
        filtered = await client.post(
            "/api/library", json={"folder": folder, "favorite": True, "q": "лето"}
        )
        assert filtered.json()["items"][0]["title"] == "Каникулы"
        assert (await client.delete("/api/collections/" + folder)).status_code == 200
        share = await client.post(
            "/api/shares",
            json={"ids": [aid], "name": "Фото", "max_views": 1, "password": "example"},
        )
        token = {"token": share.json()["url"].split("/")[-1]}
        assert (await other.post("/api/public", json=token)).status_code == 403
        token["password"] = "example"
        assert (await other.post("/api/public", json=token)).status_code == 200
        assert (await client.post("/api/public", json=token)).status_code == 410
        public = f"/api/public/{share.json()['id']}/{aid}"
        assert (await other.get(public)).content == data
        assert (await other.get(public + "?download=true")).status_code == 403
        pin = {"pin": "385274"}
        assert (await client.post("/api/safe/pin", json=pin)).status_code == 200
        await change("hide")
        assert (await other.get(public)).status_code == 403
        assert (await client.post("/api/safe/lock")).status_code == 200
        assert (await client.get(media)).status_code == 404
        assert (await client.post("/api/safe/unlock", json={"pin": "111111"})).status_code == 403
        assert (await client.post("/api/safe/unlock", json=pin)).status_code == 200
        await change("reveal")
        assert (await other.get(public)).status_code == 403
        await change("trash")
        await change("restore")
        await change("trash")
        await change("forget")
        assert (await client.get(media)).status_code == 404
        assert (await client.post("/api/logout")).status_code == 200
        assert (await client.get("/api/me")).status_code == 401


async def test_last_chunk_recovery_after_rollback(runtime: Runtime) -> None:
    ws = runtime.workspace
    owner = runtime.settings.telegram.owner_id
    assert ws and owner
    async with browser(runtime) as client:
        uid = await login(client, owner)
        result = await client.post("/api/uploads", json={"name": "readme.txt", "size": 8})
        key = UUID(result.json()["id"])
        async with ws.sessions.begin() as db:
            actor = await actor_for(db, uid, owner)
            await assets.append(db, ws, actor, key, 0, b"1234")
        async with ws.sessions() as db:
            await assets.append(db, ws, actor, key, 4, b"5678")
            await db.rollback()
        assert (await client.get(f"/api/uploads/{key}")).json()["received"] == 4
        async with ws.sessions.begin() as db:
            final = await assets.append(db, ws, actor, key, 4, b"abcd")
        assert (await client.get(f"/api/media/{final.asset}?download=true")).content == b"1234abcd"
        assert (await client.post("/api/library", json={})).json()["total"] == 1
        async with ws.sessions.begin() as db:
            await db.execute(
                text("UPDATE gallery.uploads SET expires_at=now()-interval '1 hour' WHERE id=:key"),
                {"key": key},
            )
        await assets.cleanup(ws)
        assert (await client.get(f"/api/media/{final.asset}?download=true")).content == b"1234abcd"


async def test_upload_reservation_and_expiry(runtime: Runtime) -> None:
    ws = runtime.workspace
    owner = runtime.settings.telegram.owner_id
    assert ws and owner
    async with browser(runtime) as client:
        uid = await login(client, owner)

        async def reserve() -> httpx.Response:
            return await client.post("/api/uploads", json={"name": "part", "size": 700000})

        results = await asyncio.gather(reserve(), reserve())
        assert sorted(r.status_code for r in results) == [200, 413]
        key = UUID(next(r.json()["id"] for r in results if r.status_code == 200))
        path = assets.staging(ws, key)
        path.write_bytes(b"partial")
        orphan = ws.storage.resolve_path(f"library/{uid.hex}/{key.hex}/original")
        orphan.parent.mkdir(parents=True)
        orphan.write_bytes(b"uncommitted")
        async with ws.sessions.begin() as db:
            await db.execute(
                text("UPDATE gallery.uploads SET expires_at=now()-interval '1 hour' WHERE id=:key"),
                {"key": key},
            )
        await assets.cleanup(ws)
        assert not path.exists() and not orphan.exists()
        assert (await client.get(f"/api/uploads/{key}")).status_code == 404
        assert (await reserve()).status_code == 200


@pytest.mark.parametrize("use_reply", [False, True])
async def test_private_music_link_roundtrip(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, use_reply: bool
) -> None:
    owner = runtime.settings.telegram.owner_id
    ws = runtime.workspace
    assert owner and ws
    router = TelegramUpdateRouter(
        session_factory=ws.sessions,
        gateway=ws.gateway,
        download_service=ws.ops.downloads,
        job_service=ws.ops.jobs,
        workspace=ws,
    )
    test_file = tmp_path / "silence.mp3"
    await asyncio.to_thread(
        subprocess.run,
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=mono",
            "-t",
            "1",
            str(test_file),
        ],
        check=True,
    )
    audio = test_file.read_bytes()
    track = uuid4().int % 10**10
    url = f"https://music.yandex.ru/album/10/track/{track}?utm_source=desktop"
    alias = f"https://music.yandex.ru/track/{track}"
    sends: list[str] = []
    deleted: list[int] = []

    async def send(
        _self: object,
        method: str,
        fields: dict[str, Any],
        files: dict[str, tuple[str, Any, str | None]],
    ) -> dict[str, int]:
        assert method == "sendAudio" and fields["chat_id"] == owner
        assert files["audio"][1].read() == audio
        assert "Источник:" in fields["caption"] and "Яндекс Музыка" in fields["caption"]
        assert "utm_source" not in fields["caption"]
        sends.append(method)
        return {"message_id": len(sends) + 400}

    async def call(_self: object, method: str, payload: dict[str, Any]) -> object:
        if method == "getFile":
            return {"file_path": "test.mp3", "file_size": len(audio)}
        if method == "deleteMessage":
            assert payload["chat_id"] == owner
            deleted.append(payload["message_id"])
            return True
        if method == "sendChatAction":
            assert payload["action"] == "typing"
            return True
        assert (
            method == "sendMessage"
            and "карточку трека" in payload["text"]
            and 'Источник: <a href="https://music.yandex.ru/' in payload["text"]
            and "utm_source" not in payload["text"]
        )
        assert "reply_parameters" not in payload
        sends.append(method)
        return {"message_id": len(sends) + 400}

    async def stream(_self: object, path: str) -> AsyncIterator[bytes]:
        assert path == "test.mp3"
        yield audio

    async def message(mid: int, **fields: Any) -> None:
        await router.handle(
            parse_update(
                {
                    "update_id": uuid4().int % 10**16,
                    "message": {
                        "message_id": mid,
                        "chat": {"id": owner, "type": "private"},
                        "from": {"id": owner, "is_bot": False, "first_name": "Test"},
                        **fields,
                    },
                }
            )
        )

    async def cleanup_count() -> int:
        async with ws.sessions() as db:
            return int(
                await db.scalar(
                    text(
                        "SELECT count(*) FROM jobs.jobs WHERE type='telegram_cleanup' AND owner_user_id=:uid"
                    ),
                    {"uid": uid},
                )
                or 0
            )

    monkeypatch.setattr(TelegramBotApiClient, "call_multipart", send)
    monkeypatch.setattr(TelegramBotApiClient, "call", call)
    monkeypatch.setattr(TelegramGateway, "download_file", stream)
    ws.http.resolver = PublicDNS()
    ws.http.transport = httpx.MockTransport(lambda req: httpx.Response(404))
    async with browser(runtime) as client, browser(runtime) as other:
        uid = await login(client, owner)
        stranger = await login(other, owner + 1)
        await message(10, text=url)
        assert not deleted and not sends and await cleanup_count() == 1
        await dispatch(runtime, uid, "telegram_cleanup")
        assert deleted == [10]
        await dispatch(runtime, uid, "download", failure="music_metadata_unavailable")
        await dispatch(runtime, uid, "delivery")
        assert sends[-1] == "sendMessage" and await cleanup_count() == 1
        fields: dict[str, Any] = {
            "audio": {"file_id": "test", "file_name": "silence.mp3", "file_size": len(audio)}
        }
        if use_reply:
            fields["reply_to_message"] = {"message_id": 10, "from": {"id": owner}, "text": url}
        else:
            fields["caption"] = url
        await message(11, **fields)
        await dispatch(runtime, uid, "telegram_import")
        await dispatch(runtime, uid, "delivery")
        assert sends[-1] == "sendAudio" and await cleanup_count() == 1
        await message(12, text=alias)
        assert deleted == [10] and await cleanup_count() == 2
        await dispatch(runtime, uid, "telegram_cleanup")
        await dispatch(runtime, uid, "download")
        await dispatch(runtime, uid, "delivery")
        assert sends[-1] == "sendAudio" and await cleanup_count() == 2
        assert deleted == [10, 12]
        assert (await client.put("/api/preferences", json={"keep_links": True})).status_code == 200
        await message(13, text=url)
        await dispatch(runtime, uid, "download")
        await dispatch(runtime, uid, "delivery")
        assert sends[-1] == "sendAudio" and await cleanup_count() == 2
        assert (
            await other.post("/api/submit", json={"text": url, "key": str(uuid4())})
        ).status_code == 200
        await dispatch(runtime, stranger, "download", failure="music_metadata_unavailable")
        await dispatch(runtime, stranger, "delivery")
        assert sends[-1] == "sendMessage"
        await message(15, text="/song Silence")
        await dispatch(runtime, uid, "telegram_cleanup")
        await dispatch(runtime, uid, "delivery")
        assert sends[-1] == "sendAudio" and deleted[-1] == 15
        saved = (await client.post("/api/library", json={})).json()["items"][0]
        assert (
            await client.patch("/api/library", json={"op": "trash", "ids": [saved["id"]]})
        ).status_code == 200
        await message(14, text=url)
        await dispatch(runtime, uid, "download", failure="music_metadata_unavailable")
        await dispatch(runtime, uid, "delivery")
        assert sends[-1] == "sendMessage" and await cleanup_count() == 3


@pytest.mark.parametrize("scenario", ["full", "miss", "invalid", "network"])
async def test_open_audio_catalogues(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scenario: str
) -> None:
    owner = runtime.settings.telegram.owner_id
    ws = runtime.workspace
    assert owner and ws
    track = str(uuid4().int % 10**11)
    url = f"https://music.yandex.ru/album/123/track/{track}"
    mp3 = tmp_path / "silence.mp3"
    await asyncio.to_thread(
        subprocess.run,
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=mono",
            "-t",
            "2",
            str(mp3),
        ],
        check=True,
    )
    audio = mp3.read_bytes()
    order: list[str] = []
    sent: list[str] = []

    def serve(request: httpx.Request) -> httpx.Response:
        host = request.url.host or ""
        order.append(host)
        assert "cookie" not in request.headers
        if host == "api.music.yandex.ru":
            if request.url.path in {f"/tracks/{track}:123", f"/tracks/{track}"}:
                if scenario == "network":
                    return httpx.Response(503)
                return httpx.Response(
                    200,
                    json={
                        "result": [
                            {
                                "id": track,
                                "title": "Silence",
                                "durationMs": 2000,
                                "available": True,
                                "coverUri": "https://avatars.yandex.net/test",
                                "artists": [{"name": "Test Artist"}],
                                "albums": [{"id": "123"}],
                            }
                        ]
                    },
                )
            if request.url.path.endswith("/download-info"):
                if scenario == "miss":
                    return httpx.Response(200, json={"result": []})
                return httpx.Response(
                    200,
                    json={
                        "result": [
                            {
                                "preview": False,
                                "codec": "mp3",
                                "downloadInfoUrl": "https://api.music.yandex.net/download/test",
                            }
                        ]
                    },
                )
        if host == "api.music.yandex.net" and request.url.path == "/download/test":
            return httpx.Response(
                200,
                text=(
                    "<download-info><host>media.yandex.net</host>"
                    "<path>/test/path</path><ts>123</ts><s>sig</s></download-info>"
                ),
            )
        if host == "media.yandex.net" and request.url.path.startswith("/get-mp3/"):
            return httpx.Response(
                200,
                content=audio if scenario == "full" else b"broken",
                headers={"content-type": "audio/mpeg"},
            )
        raise AssertionError(f"unexpected request: {request.url}")

    async def send(
        _self: object,
        method: str,
        fields: dict[str, Any],
        files: dict[str, tuple[str, Any, str | None]],
    ) -> dict[str, int]:
        assert method == "sendAudio" and fields["chat_id"] == owner
        assert fields["title"] == "Silence" and fields["performer"] == "Test Artist"
        assert files["audio"][1].read() == audio and "utm_" not in fields["caption"]
        assert url in fields["caption"] and "Яндекс Музыка" in fields["caption"]
        sent.append(method)
        return {"message_id": 45}

    async def call(_self: object, method: str, payload: dict[str, Any]) -> object:
        if method == "sendChatAction":
            sent.append(method)
            return True
        if method == "sendMessage":
            assert scenario in {"miss", "invalid", "network"}
            assert f'Источник: <a href="{url}">Яндекс Музыка</a>' in payload["text"]
            expected = {
                "miss": "полную запись",
                "invalid": "повреждённый",
                "network": "карточку трека",
            }[scenario]
            assert expected in payload["text"]
            sent.append(method)
            return {"message_id": 46}
        assert method == "deleteMessage" and payload["message_id"] == 111
        sent.append(method)
        return True

    async def no_external(*_args: object, **_kwargs: object) -> None:
        return None

    ws.http.transport = httpx.MockTransport(serve)
    ws.http.resolver = PublicDNS()
    monkeypatch.setattr(TelegramBotApiClient, "call_multipart", send)
    monkeypatch.setattr(TelegramBotApiClient, "call", call)
    monkeypatch.setattr(OpenAudioBackend, "_search_external", no_external)
    async with browser(runtime) as client:
        uid = await login(client, owner)
        router = TelegramUpdateRouter(
            session_factory=ws.sessions,
            gateway=ws.gateway,
            download_service=ws.ops.downloads,
            job_service=ws.ops.jobs,
            workspace=ws,
        )
        await router.handle(
            parse_update(
                {
                    "update_id": uuid4().int % 10**16,
                    "message": {
                        "message_id": 111,
                        "chat": {"id": owner, "type": "private"},
                        "from": {"id": owner, "is_bot": False, "first_name": "Test"},
                        "text": url + "?utm_source=desktop",
                    },
                }
            )
        )
        await dispatch(runtime, uid, "telegram_cleanup")
        assert sent == ["sendChatAction", "deleteMessage"]
        if scenario == "network":
            await dispatch(runtime, uid, "download", failure="music_metadata_unavailable")
        else:
            await dispatch(runtime, uid, "download")
            failure = {"miss": "music_not_found", "invalid": "music_audio_invalid"}.get(scenario)
            await dispatch(runtime, uid, "asset_acquisition", failure=failure)
        await dispatch(runtime, uid, "delivery")
        if scenario == "network":
            assert order == ["api.music.yandex.ru", "api.music.yandex.ru"]
        else:
            assert order[:2] == ["api.music.yandex.ru", "api.music.yandex.ru"]
        assert (await client.get("/api/bookmarks")).json() == []
        queue = (await client.get("/api/queue")).json()["items"][0]
        if scenario != "full":
            assert sent[-1] == "sendMessage" and queue["status"] == "failed"
            assert not list(ws.storage.root.rglob("*.mp3"))
        else:
            assert sent[-1] == "sendAudio" and queue["delivery"] == "sent"
            assert len(list((ws.storage.root / "media_storage" / "ym").rglob("*.mp3"))) == 1
        assert sent.count("deleteMessage") == 1
        assert not list(ws.storage.temp_root.glob("*.mp3"))


async def test_miniapp_bookmark_delivery(runtime: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    owner = runtime.settings.telegram.owner_id
    assert owner
    sent: list[str] = []

    async def send(_self: object, method: str, payload: dict[str, Any]) -> dict[str, int]:
        assert method == "sendMessage" and payload["chat_id"] == owner
        sent.append(payload["text"])
        return {"message_id": len(sent)}

    monkeypatch.setattr(TelegramBotApiClient, "call", send)
    async with browser(runtime) as client:
        uid = await login(client, owner)
        sources = (await client.get("/api/sources")).json()
        assert {s["key"] for s in sources} == {
            "youtube",
            "instagram",
            "generic_web",
            *PUBLIC,
            *SERVICES,
        }
        assert {s["key"] for s in sources if s["links_only"]} == set(SERVICES) - {
            "yandex_music",
            "spotify",
            "soundcloud",
        }
        for key, (_, hosts) in SERVICES.items():
            if key in {"yandex_music", "spotify", "soundcloud"}:
                continue
            url = f"https://{hosts[0]}/track/{uuid4().int % 10**15}"
            request = {"text": url, "key": str(uuid4())}
            response = await client.post("/api/submit", json=request)
            assert response.status_code == 200
            assert (await client.post("/api/submit", json=request)).json() == response.json()
            await dispatch(runtime, uid, "download")
            active = (await client.get("/api/queue?active=true")).json()["items"]
            assert active and active[0]["id"] == response.json()["id"]
            assert (
                await client.post(
                    "/api/queue/" + response.json()["id"] + "/retry", json={"key": str(uuid4())}
                )
            ).status_code == 409
            await dispatch(runtime, uid, "delivery")
            assert f'href="{url}"' in sent[-1] and "аудиофайл" in sent[-1]
            assert not (await client.get("/api/queue?active=true")).json()["items"]
            bookmark = (await client.get("/api/bookmarks")).json()[0]
            assert bookmark["source"] == key and bookmark["url"] == url
            assert (await client.delete("/api/bookmarks/" + bookmark["id"])).status_code == 200


async def test_editor_and_delivery(
    runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = runtime.settings.telegram.owner_id
    assert owner
    file = await video_fixture(tmp_path)
    await verify_editor(runtime, owner, file, monkeypatch)


async def video_fixture(tmp_path: Path) -> Path:
    file = tmp_path / "video.mp4"
    await asyncio.to_thread(
        subprocess.run,
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=size=160x120:duration=2",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=stereo",
            "-t",
            "2",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-c:a",
            "aac",
            str(file),
        ],
        check=True,
    )
    return file


async def verify_editor(
    runtime: Runtime, owner: int, file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[tuple[str, str]] = []

    async def send(
        _self: object,
        method: str,
        data: dict[str, Any],
        files: dict[str, tuple[str, Any, str | None]],
    ) -> dict[str, int]:
        assert data["chat_id"] == owner
        name, stream, _ = next(iter(files.values()))
        assert stream.read(8)
        sent.append((method, name))
        return {"message_id": len(sent)}

    monkeypatch.setattr(TelegramBotApiClient, "call_multipart", send)
    async with browser(runtime) as client:
        uid = await login(client, owner)
        aid = await upload(client, await asyncio.to_thread(file.read_bytes), "clip.mp4")
        for target in ("video", "audio", "image", "remux", "video_note"):
            settings: dict[str, object] = {"key": str(uuid4()), "kind": target}
            if target != "remux":
                settings["segments"] = [{"start": 0.1, "end": 1.5}]
            if target == "video":
                settings.update(speed=1.25, crop="square", rotate=90, equalizer=[1, 2, 0, 0, 0])
            job = await client.post(f"/api/library/{aid}/render", json=settings)
            assert job.status_code == 200
            await dispatch(runtime, uid, "media_edit")
            edit = (await client.get("/api/queue")).json()["edits"][0]
            assert edit["id"] == job.json()["id"] and edit["output"]
            result = (await client.get("/api/library/" + edit["output"])).json()
            assert result["kind"] == ({"remux": "video", "video_note": "video"}.get(target, target))
            if target == "video_note":
                assert result["width"] == result["height"] == 640
        for kind in ("document", "video_note"):
            assert (
                await client.post(
                    "/api/send", json={"ids": [aid], "key": str(uuid4()), "kind": kind}
                )
            ).status_code == 200
            await dispatch(runtime, uid, "delivery")
        assert sent[0] == ("sendDocument", "clip.mp4")
        assert sent[1][0] == "sendVideoNote"


@pytest.mark.parametrize("source", [*PUBLIC, "youtube", "instagram", "generic_web"])
async def test_source_to_library(
    runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """Only the provider/Telegram boundaries are substituted. Use actual media and job leases."""
    ws = runtime.workspace
    owner = runtime.settings.telegram.owner_id
    assert ws and owner
    identifier = uuid4().hex[:11]
    urls = {
        **PUBLIC,
        "youtube": f"https://youtu.be/{identifier}",
        "instagram": f"https://www.instagram.com/reel/{identifier}/",
        "generic_web": f"https://media.example/{identifier}.mp4",
    }
    data = (await video_fixture(tmp_path)).read_bytes()
    cdn = "https://scontent.cdninstagram.com/clip.mp4"

    async def extract(_self: object, url: str, **options: Any) -> dict[str, object]:
        assert not options.get("cookies_file")
        if source in PUBLIC:
            assert options.get("public_source") == source
        return {"id": identifier, "title": "Тест", "url": cdn, "ext": "mp4", "duration": 2}

    async def download(_self: object, url: str, **options: Any) -> Path:
        assert options["mode"] == "video" and not options.get("cookies_file")
        if source in PUBLIC:
            assert options["public_source"] == source and options["public_item"] == (1, identifier)
        path = Path(options["output_dir"]) / "clip.mp4"
        path.write_bytes(data)
        return path

    async def thread(_self: object, target: Target) -> Post:
        return Post("Test", "Post", "Author", (ThreadMedia(identifier, cdn, None),))

    def serve(request: httpx.Request) -> httpx.Response:
        assert str(request.url) in {cdn, urls["generic_web"]}
        return httpx.Response(200, headers={"Content-Type": "video/mp4"}, content=data)

    sent: list[str] = []
    delivered: list[bytes] = []

    async def send(
        _self: object,
        method: str,
        fields: dict[str, Any],
        files: dict[str, tuple[str, Any, str | None]],
    ) -> dict[str, int]:
        assert fields["chat_id"] == owner and method == "sendVideo"
        assert f'Источник: <a href="{urls[source]}">' in fields["caption"]
        assert fields["parse_mode"] == "HTML"
        video = files["video"][1].read()
        assert video.index(b"moov") < video.index(b"mdat")
        delivered.append(video)
        sent.append(method)
        return {"message_id": 1}

    monkeypatch.setattr(YtDlpRunner, "extract", extract)
    monkeypatch.setattr(YtDlpRunner, "download", download)
    monkeypatch.setattr(ThreadsReader, "read", thread)
    monkeypatch.setattr(TelegramBotApiClient, "call_multipart", send)
    ws.http.transport = httpx.MockTransport(serve)
    ws.http.resolver = PublicDNS()
    async with browser(runtime) as client:
        uid = await login(client, owner)
        response = await client.post(
            "/api/submit", json={"text": urls[source], "key": str(uuid4())}
        )
        assert response.status_code == 200
        for kind in ("download", "asset_acquisition", "delivery"):
            await dispatch(runtime, uid, kind)
        assert sent == ["sendVideo"]
        item = (await client.get("/api/queue")).json()["items"][0]
        assert item["delivery"] == "sent" and item["ready"] == 1 and item["status"] == "completed"
        page = (await client.post("/api/library", json={})).json()
        assert page["total"] == 1
        file = page["items"][0]
        assert file["source"] == source and file["kind"] == "video" and file["duration"]
        assert (await client.get("/api/media/" + file["id"])).content == delivered[0]
        if source == "youtube":
            # A replay of a legacy faststart MP4 must still use sendVideo.
            async with ws.sessions.begin() as db:
                await db.execute(
                    text("UPDATE media.assets SET mime_type=NULL WHERE id=:id"),
                    {"id": UUID(file["id"])},
                )
            replay = await client.post("/api/send", json={"ids": [file["id"]], "key": str(uuid4())})
            assert replay.status_code == 200
            await dispatch(runtime, uid, "delivery")
            assert sent == ["sendVideo", "sendVideo"] and delivered[0] == delivered[1]


async def test_admin_approval_maintenance_and_block(runtime: Runtime) -> None:
    owner = runtime.settings.telegram.owner_id
    assert owner
    async with browser(runtime) as admin, browser(runtime) as member:
        await login(admin, owner)
        initial = (await admin.get("/api/admin")).json()["policy"]
        try:
            assert (
                await admin.patch(
                    "/api/admin", json={"approval_required": True, "maintenance": True}
                )
            ).status_code == 200
            uid = await login(member, owner + 1)
            path = f"/api/admin/people/{uid}"
            assert (await member.get("/api/sources")).status_code == 403
            assert (await admin.post(path, json={"action": "approve"})).status_code == 200
            request = {"text": "https://open.spotify.com/track/test", "key": str(uuid4())}
            result = await member.post("/api/submit", json=request)
            assert result.json()["deferred"]
            rid = result.json()["id"]
            assert (await admin.patch("/api/admin", json={"maintenance": False})).status_code == 200
            assert not (await member.get("/api/queue")).json()["items"][0]["deferred"]
            assert (await member.delete(f"/api/queue/{rid}")).status_code == 200
            assert (await admin.post(path, json={"action": "promote"})).status_code == 200
            assert (await member.get("/api/admin")).status_code == 200
            assert (await member.patch("/api/admin", json={"maintenance": True})).status_code == 403
            assert (await admin.post(path, json={"action": "demote"})).status_code == 200
            assert (await member.get("/api/admin")).status_code == 403
            assert (await admin.post(path, json={"action": "block"})).status_code == 200
            assert (await member.get("/api/me")).status_code == 401
            assert (await admin.post(path, json={"action": "restore"})).status_code == 200
            assert (await member.get("/api/me")).status_code == 401
        finally:
            assert (await admin.patch("/api/admin", json=initial)).status_code == 200


async def test_worker_skips_saturated_key_and_honors_cancel(runtime: Runtime) -> None:
    worker = runtime.job_worker
    queue = uuid4().hex
    async with runtime.session_factory.begin() as db:
        for index in range(23):
            job, _ = await runtime.job_service.enqueue(
                db,
                "download",
                JobResourceClass.NETWORK,
                f"{queue}:{index}",
                {},
                priority=index + 1,
                concurrency_key=queue if index < 22 else None,
            )
            await db.execute(
                text("UPDATE jobs.jobs SET queue_name=:q WHERE id=:jid"),
                {"q": queue, "jid": job.id},
            )
    async with runtime.session_factory.begin() as db:
        first = await worker.repository.claim_next_job(db, worker.worker_id, 90, queue_name=queue)
        assert first and first[0].concurrency_key == queue
    async with runtime.session_factory.begin() as db:
        other = await worker.repository.claim_next_job(db, worker.worker_id, 90, queue_name=queue)
        assert other and other[0].concurrency_key is None
        running = first[0]
        assert running.lease_token
        assert await worker.repository.request_cancel(db, running.id)
        await worker.repository.fail(db, running.id, running.lease_token, "transient", "retry", 10)
        cancelled = await worker.repository.get_job(db, running.id)
        assert cancelled and cancelled.status == "cancelled"
        assert other[0].lease_token
        await worker.repository.fail(
            db,
            other[0].id,
            other[0].lease_token,
            "transport",
            f"GET https://example.test/bot{TEST_BOT_TOKEN}/getMe?key=hidden",
            None,
        )
        failed = await worker.repository.get_job(db, other[0].id)
        assert (
            failed and failed.last_error_message == "GET https://example.test/bot[REDACTED]/getMe"
        )
        await db.execute(
            text(
                "UPDATE jobs.jobs SET status='cancelled',finished_at=now() WHERE queue_name=:q AND status='pending'"
            ),
            {"q": queue},
        )


async def test_channel_actions(runtime: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    owner = runtime.settings.telegram.owner_id
    assert owner

    async def check(_self: object, target: str, uid: int) -> tuple[int, str] | None:
        return (-100123456789, "Тест") if uid == owner and target == "@testchannel" else None

    monkeypatch.setattr(TelegramGateway, "posting_channel", check)
    async with browser(runtime) as client:
        await login(client, owner)
        url = "/api/channels"
        item = {"op": "bind", "source": "youtube"}
        assert (await client.post(url, json={**item, "target": "@denied"})).status_code == 403
        assert (await client.post(url, json={**item, "target": "@testchannel"})).status_code == 200
        assert not (await client.get(url)).json()[0]["enabled"]
        for op in ("enable", "disable", "unbind"):
            assert (await client.post(url, json={**item, "op": op})).status_code == 200
            rows = (await client.get(url)).json()
            if op == "unbind":
                assert rows == []
            else:
                assert rows[0]["enabled"] == (op == "enable")
