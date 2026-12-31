from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from mybots.jobs.pressure import LoadLimits
from mybots.sources.songs import SongCatalog, song_answer, song_query
from mybots.storage.http import SafeHttpClient
from mybots.telegram.song import own_audio


def test_adaptive_load_recovery(tmp_path: Path) -> None:
    (tmp_path / "memory.max").write_text("1000")
    (tmp_path / "memory.current").write_text("300")
    (tmp_path / "memory.stat").write_text("inactive_file 100")
    (tmp_path / "cpu.max").write_text("200000 100000")
    (tmp_path / "cpu.stat").write_text("usage_usec 0")
    load = LoadLimits(tmp_path)
    with patch("mybots.jobs.pressure.time.monotonic", side_effect=[2, 4, 4.5, 6, 8, 10, 12]):
        assert load.limit(6) == 6
        (tmp_path / "cpu.stat").write_text("usage_usec 3900000")
        assert load.limit(6) == 3
        assert load.limit(1) == 1
        (tmp_path / "memory.current").write_text("1010")
        assert load.limit(6) == 1
        (tmp_path / "memory.current").write_text("500")
        assert [load.limit(6) for _ in range(3)] == [1, 1, 6]


class Resolver:
    def resolve(self, hostname: str, port: int) -> list[str]:
        return ["8.8.8.8"]


async def test_song_metadata_only_order_and_noise() -> None:
    calls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if request.url.host == "api.deezer.com":
            return httpx.Response(
                200,
                json={"data": [{"id": 21, "artist": {"name": "Lou Bega"}, "title": "Mambo No. 5"}]},
            )
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "trackId": 12,
                        "collectionId": 3,
                        "artistName": "Mr Lambo",
                        "trackName": "Mango",
                        "previewUrl": "https://ignored.example/audio",
                    }
                ]
            },
        )

    api = SongCatalog(SafeHttpClient(resolver=Resolver(), transport=httpx.MockTransport(respond)))
    q = song_query("## Mango\n\nMister Lambo. Альбом Mango")
    assert q == "mango mr lambo"
    matches = await api.search(q)
    assert len(matches) == 1 and matches[0].title == "Mango"
    assert matches == await api.search(song_query("Исполнитель Mr Lambo — Название Mango"))
    assert sorted(calls) == ["api.deezer.com", "itunes.apple.com"]
    assert "Источник" in matches[0].caption and "music.apple.com" in matches[0].url
    assert "Mambo" not in song_answer(q, matches)
    assert "Источник" in song_answer("песня", [])
    assert (
        own_audio(
            {
                "reply_to_message": {
                    "from": {"id": 4},
                    "chat": {"id": 2},
                    "audio": {"file_id": "foreign"},
                }
            },
            2,
        )
        is None
    )


@pytest.mark.parametrize(
    "url,canonical",
    [
        ("https://vk.com/video_ext.php?oid=-123&id=456", "https://vk.com/video-123_456"),
        ("https://vk.ru/feed?z=%2Fclip-123_456%2Fextra", "https://vk.com/clip-123_456"),
        (
            "https://www.tiktok.com/@test/video/6984138651336838402?is_from_webapp=1",
            "https://www.tiktok.com/@test/video/6984138651336838402",
        ),
        ("https://vt.tiktok.com/Abcde123/", "https://vt.tiktok.com/Abcde123/"),
    ],
)
def test_shared_public_video_links(url: str, canonical: str) -> None:
    from mybots.sources.public_video.catalog import parse_url

    assert parse_url(url).url == canonical


def test_phone_guides_match_roles_commands_and_formats() -> None:
    import re

    from mybots.telegram import commands
    from mybots.telegram.channels import CHANNEL_COMMANDS
    from mybots.telegram.workspace_commands import ADMIN_COMMANDS, PC_COMMANDS, admin_help

    folder = Path(commands.__file__).parent

    def tokens(body: str) -> set[str]:
        return set(re.findall(r"[/@][A-Za-z0-9_]+", body))

    def guide(stem: str) -> set[str]:
        md = (folder / f"{stem}.md").read_text(encoding="utf-8")
        plain = (folder / f"{stem}.txt").read_text(encoding="utf-8")
        assert re.sub(r"^#{1,2} ", "", md.replace(chr(96), ""), flags=re.M) == plain
        assert max(map(len, plain.splitlines())) < 300
        return tokens(plain)

    user = guide("MyBots")
    admin = guide("MyBots-Admin")
    owner = guide("MyBots-Owner")
    library = guide("MyBots-Library")
    archive = {"/mon", "/moff"}
    privileged = ADMIN_COMMANDS | commands.REPORT_COMMANDS
    owner_only = PC_COMMANDS | (commands.REPORT_COMMANDS - {"/user"}) | {"/off", "/on"} | archive
    public = {"/" + name for name in commands.MENU} | CHANNEL_COMMANDS | commands.FAST_COMMANDS
    assert public - commands.LIBRARY_COMMANDS - privileged <= user
    assert not (user & commands.LIBRARY_COMMANDS)
    assert not ((user | library) & privileged)
    assert commands.LIBRARY_COMMANDS - archive <= library
    assert ADMIN_COMMANDS - owner_only <= admin
    assert not (admin & owner_only)
    assert privileged - archive <= owner
    assert not tokens(admin_help(owner=False, telegram_only=False)) & owner_only
    assert not tokens(admin_help(owner=True, telegram_only=True)) & archive
    assert privileged - {"/admin"} <= tokens(admin_help(owner=True, telegram_only=False))
