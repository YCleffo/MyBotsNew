from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mybots.activity import Activity, public_source
from mybots.journal import journal, received, write


@pytest.mark.parametrize(
    ("url", "visible"),
    [
        (
            "https://name:secret@www.youtube.com/watch?v=ABcd_3-4fgh&token=private#secret",
            "https://youtu.be/ABcd_3-4fgh",
        ),
        ("https://vk.com/video-123_456?secret=1", "https://vk.com/video-123_456"),
        (
            "https://www.instagram.com/p/abc-123/?sessionid=private",
            "https://www.instagram.com/p/abc-123/",
        ),
        ("https://vk.ru/video_ext.php?oid=-17&id=42&hash=private", "https://vk.com/video-17_42"),
        ("https://vt.tiktok.com/AbCdE/?auth=secret", "https://vt.tiktok.com/AbCdE/"),
        ("https://www.twitch.tv/videos/12345?token=hidden", "https://www.twitch.tv/videos/12345"),
        (
            "https://m.facebook.com/watch/?v=12345&auth=hidden",
            "https://www.facebook.com/watch/?v=12345",
        ),
        ("https://youtu.be/ABcd_3-4fgh?si=hidden", "https://youtu.be/ABcd_3-4fgh"),
        (
            "https://youtube.com/@channel/community?lb=Post_123&auth=hidden",
            "https://www.youtube.com/post/Post_123",
        ),
        (
            "https://youtube.com/playlist?list=PLabc&auth=hidden",
            "https://www.youtube.com/playlist?list=PLabc",
        ),
        (
            "https://soundcloud.com/some-band/a-song?si=hidden",
            "https://soundcloud.com/some-band/a-song",
        ),
        ("https://soundcloud.com/some-band/a-song/s-private", "soundcloud.com"),
        ("https://www.deezer.com/track/23?sig=private", "https://www.deezer.com/track/23"),
        (
            "https://music.apple.com/us/album/234?i=567&auth=hidden",
            "https://music.apple.com/us/album/234?i=567",
        ),
        ("https://cdn.example/private/audio.mp3?token=private", "cdn.example"),
        ("https://t.me/+private", "t.me"),
        ("https://invalid.test:bad/private", ""),
        ("https://api.telegram.org/file/bot123456:private/private", "api.telegram.org"),
        ("file:///hidden", ""),
    ],
)
def test_public_source(url: str, visible: str) -> None:
    assert public_source(url) == visible


def test_safe_daily_rotation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    previous = datetime.now(UTC) - timedelta(days=1)
    current = tmp_path / "commands.log"
    current.write_text("previous\n", encoding="utf-8")
    os.utime(current, (previous.timestamp(), previous.timestamp()))
    unrelated = tmp_path / "unrelated.log"
    unrelated.write_text("keep", encoding="utf-8")
    (tmp_path / "commands.log.2000-01-01").write_text("old", encoding="utf-8")
    with journal(tmp_path, backups=1):
        received(101, "name\nhidden", "/help", ["https://other.example/private#hidden"])
        received(101, "name", "", ["https://youtube.com/watch?v=ABcd_3-4fgh&secret=hidden"])
        write(
            Activity(
                datetime.now(UTC), 101, "okay", "test", "видео", "ошибка", error="upload_failed"
            )
        )
    assert "/help" in current.read_text(encoding="utf-8")
    assert (tmp_path / f"commands.log.{previous:%Y-%m-%d}").read_text(
        encoding="utf-8"
    ) == "previous\n"
    assert not (tmp_path / "commands.log.2000-01-01").exists()
    assert unrelated.read_text(encoding="utf-8") == "keep"
    console = capsys.readouterr().out
    assert "Источник → https://youtu.be/ABcd_3-4fgh" in console
    assert "Источник (сайт) → https://other.example/" in console
    plain = (tmp_path / "downloads.log").read_text(encoding="utf-8")
    assert "Источник → https://youtu.be/ABcd_3-4fgh" in plain and "\x1b" not in plain
    assert "hidden" not in console and "private" not in console and "upload_failed" in console
    assert "upload_failed" not in (tmp_path / "downloads.log").read_text(encoding="utf-8")
    assert "upload_failed" in (tmp_path / "errors.log").read_text(encoding="utf-8")
