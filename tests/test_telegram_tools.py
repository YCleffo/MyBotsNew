"""Command grammar, input selection and the local Bot API staging boundary."""

import os
from io import BytesIO
from pathlib import Path

import pytest

from mybots.downloads.models import DownloadAction
from mybots.media.video_note import VideoNoteError
from mybots.storage.service import StorageError, StorageService
from mybots.telegram.channels import parse_channel
from mybots.telegram.commands import ParsedCommand, parse_command, tagged_action
from mybots.telegram.models import parse_message
from mybots.telegram.notes import attached_video, clip_options, copy_local_video


def test_telegram_only_storage_cannot_publish_to_library(tmp_path: Path) -> None:
    storage = StorageService(tmp_path / "library", tmp_path / "tmp", telegram_only=True)
    with pytest.raises(StorageError, match="disabled"):
        storage.write_stream(BytesIO(b"media"), "assets/old/original")
    assert not storage.root.exists()
    fresh = storage.temporary_path(".video")
    stale = storage.temporary_path(".mp4")
    os.utime(stale, (1, 1))
    key = "transient/test/original"
    storage.write_stream(BytesIO(b"pending"), key)
    pending = storage.resolve_path(key)
    os.utime(pending, (1, 1))
    storage.prune_staging()
    assert not stale.exists() and fresh.exists() and pending.exists()
    with pytest.raises(StorageError):
        storage.discard_transient("assets/old/original")
    storage.discard_transient(key)
    assert not pending.exists()


@pytest.mark.parametrize(
    ("command", "canonical", "action"),
    [
        ("/ROUND@FixtureBot", "/circle", DownloadAction.VIDEO_NOTE),
        ("/note", "/circle", DownloadAction.VIDEO_NOTE),
        ("/video_note", "/circle", DownloadAction.VIDEO_NOTE),
        ("/photo", "/image", DownloadAction.IMAGE),
        ("/cover", "/cover", DownloadAction.IMAGE),
        ("/mp3", "/audio", DownloadAction.AUDIO),
        ("/file", "/file", DownloadAction.DOCUMENT),
        ("/queue", "/status", None),
        ("/file__on", "/fileon", None),
        ("/file_off", "/fileoff", None),
    ],
)
def test_command_preserves_case_of_argument(
    command: str, canonical: str, action: DownloadAction | None
) -> None:
    url = "https://media.example/Movie?code=AbC"
    assert parse_command(f"  {command}\n{url}  ") == ParsedCommand(canonical, url, action)
    assert parse_command(url) is None


@pytest.mark.parametrize("suffix", ["@c", "@CIRCLE", "/circle", "кружок", "circle", "c", "@кружок"])
def test_circle_suffix_is_a_separate_word_after_a_link(suffix: str) -> None:
    url = "https://example.test/@circle/video?mode=c"
    assert parse_command(url) is None
    assert parse_command(f"{url} @circleon") is None
    assert parse_command(f"{url}\n{suffix} 0:15 20") == ParsedCommand(
        "/circle", f"{url} 0:15 20", DownloadAction.VIDEO_NOTE
    )


def test_media_tags_must_be_separate_words() -> None:
    assert tagged_action("https://example.test/@audio/video") is None
    assert tagged_action("https://example.test/1 @Mp4 @photo") == DownloadAction.VIDEO
    assert tagged_action("@Music\nhttps://example.test/video") == DownloadAction.AUDIO
    assert tagged_action("@pic") == DownloadAction.IMAGE
    assert tagged_action("@file") == DownloadAction.DOCUMENT


@pytest.mark.parametrize(
    ("field", "entities"), [("text", "entities"), ("caption", "caption_entities")]
)
def test_hidden_source_uses_utf16_positions_and_preserves_following_urls(
    field: str, entities: str
) -> None:
    message = parse_message(
        {
            "message_id": 4,
            "chat": {"id": 123},
            field: "🎬 Сайт @video https://example.org/2",
            entities: [
                {"type": "text_link", "offset": 3, "length": 4, "url": "https://example.org/1"}
            ],
        }
    )
    assert message and message.text
    assert message.text.split() == [
        "🎬",
        "https://example.org/1",
        "@video",
        "https://example.org/2",
    ]


def test_channel_from_command_or_forwarded_post() -> None:
    assert parse_command("/bind_YT@FixtureBot @My_Channel") == ParsedCommand(
        "/bind", "yt @My_Channel"
    )
    channel = {"id": -100123456789, "type": "channel"}
    forward = {"reply_to_message": {"forward_origin": {"chat": channel}}}
    assert parse_channel("", forward) == channel["id"]
    assert parse_channel("", {"reply_to_message": {"forward_from_chat": channel}}) == channel["id"]
    assert parse_channel("@My_Channel", forward) == "@My_Channel"
    assert parse_channel("-100123456789", {}) == channel["id"]
    assert parse_channel("invalid", forward) is None
    assert (
        parse_channel("", {"reply_to_message": {"forward_from_chat": {"id": 1, "type": "private"}}})
        is None
    )


def test_clip_timestamps_and_url_order() -> None:
    url = "https://media.example/a"
    assert clip_options("", []) == (0, 60)
    assert clip_options(f"1:02:03 0:40 {url}", [url]) == (3723, 40)
    assert clip_options(f"{url} 24:00:00", [url]) == (86400, 60)
    assert clip_options("0:59 1", []) == (59, 1)
    with pytest.raises(VideoNoteError):
        clip_options(f"{url} {url}/2", [url, f"{url}/2"])


@pytest.mark.parametrize("options", ["-1", "0:60", "24:00:01", "0 0", "0 61", "1 2 3", "nan"])
def test_invalid_clip_options(options: str) -> None:
    with pytest.raises(VideoNoteError):
        clip_options(options, [])


def test_attached_video_chooses_current_file_and_respects_limits() -> None:
    reply = {"video_note": {"file_id": "reply"}}
    assert attached_video({"reply_to_message": reply, "animation": {"file_id": "first"}}) == "first"
    assert attached_video({"reply_to_message": reply}) == "reply"
    assert attached_video({"reply_to_message": {**reply, "has_protected_content": True}}) is None
    assert attached_video({"document": {"file_id": "img", "mime_type": "image/png"}}) is None
    assert attached_video({"document": {"file_id": "movie", "mime_type": "video/mp4"}}) == "movie"
    with pytest.raises(VideoNoteError):
        attached_video({"video": {"file_id": "big", "file_size": 512 * 1024 * 1024 + 1}})


@pytest.mark.parametrize("folder", ["videos", "video_notes", "animations", "documents"])
def test_local_bot_video_is_copied_to_staging(tmp_path: Path, folder: str) -> None:
    root = tmp_path.resolve() / "api"
    source = root / "private-fixture" / folder / "sample.mp4"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"sample")
    output = tmp_path / "staging.video"
    copy_local_video(source, output, root)
    assert source.read_bytes() == output.read_bytes() == b"sample"


@pytest.mark.parametrize(
    "relative",
    [
        "elsewhere/private-fixture/videos/source.mp4",
        "api/private-fixture/photos/source.mp4",
        "api/private-fixture/videos/extra/source.mp4",
        "api/private-fixture/videos/empty.mp4",
        "api/private-fixture/videos/missing.mp4",
    ],
)
def test_local_bot_video_rejects_unexpected_paths_without_disclosing_them(
    tmp_path: Path, relative: str
) -> None:
    source = tmp_path.resolve() / relative
    source.parent.mkdir(parents=True)
    if source.name != "missing.mp4":
        source.write_bytes(b"" if source.name == "empty.mp4" else b"sample")
    output = tmp_path / "staging.video"
    with pytest.raises(VideoNoteError) as caught:
        copy_local_video(source, output, tmp_path.resolve() / "api")
    assert "private-fixture" not in str(caught.value)
    assert not output.exists()
