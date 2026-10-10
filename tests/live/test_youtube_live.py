"""Manual real YouTube network gate; excluded from mandatory offline CI."""

from __future__ import annotations

import asyncio
import os
import shlex
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from mybots.config import YoutubeSettings
from mybots.core.errors import RetryableJobError
from mybots.media.image_probe import ImageProbe
from mybots.media.probe import MediaProbe, normalize_ffprobe
from mybots.sources.backends.yt_dlp import YtDlpFetchBackend, YtDlpRunner
from mybots.sources.models import DownloadContext
from mybots.sources.youtube.adapter import YouTubeAdapter


def require_live_test_url() -> str:
    url = os.getenv("MYBOTS_YOUTUBE_LIVE_TEST_URL")
    if not url:
        pytest.skip("MYBOTS_YOUTUBE_LIVE_TEST_URL required")
    return url


def child_command_for_platform(executable: str, code: str, *, windows: bool) -> str:
    if windows:
        return subprocess.list2cmdline([executable, "-c", code])
    return shlex.join([executable, "-c", code])


class LifecycleTestRunner(YtDlpRunner):
    async def run_test_command(
        self,
        args: list[str],
        *,
        timeout_seconds: int,
        max_stdout: int,
        output_dir: Path,
        max_bytes: int | None = None,
    ) -> bytes:
        return await self._run(
            args,
            timeout_seconds=timeout_seconds,
            max_stdout=max_stdout,
            output_dir=output_dir,
            max_bytes=max_bytes,
        )


@pytest.mark.live
async def test_real_youtube_video_audio_thumbnail_and_playlist(tmp_path: Path) -> None:
    url = require_live_test_url()
    runner = YtDlpRunner()
    adapter = YouTubeAdapter(runner, YoutubeSettings(max_asset_bytes=100_000_000))
    normalized = await adapter.normalize(url)
    assert normalized.canonical_url
    for action in ("video", "audio", "image", "metadata_only"):
        content = await adapter.resolve(
            DownloadContext(
                uuid.uuid4(),
                url,
                normalized.normalized_url,
                action,
            )
        )
        assert content.external_id and len(content.items) == 1
        if action == "metadata_only":
            assert not content.items[0].variants
            continue
        spec = content.items[0].variants[0].fetch_spec
        assert spec is not None
        backend = YtDlpFetchBackend(runner)
        async with backend.stream(spec) as response:
            path = tmp_path / f"{action}.media"
            with path.open("wb") as file:
                async for chunk in response.chunks:
                    file.write(chunk)
            assert path.stat().st_size > 0
            if action == "image":
                assert ImageProbe().inspect(path, response.content_type).mime_type == "image/jpeg"
            else:
                inspection = normalize_ffprobe(
                    await MediaProbe("ffprobe").probe(path),
                    response.content_type,
                )
                assert inspection.duration_ms and inspection.duration_ms > 0

    playlist_url = os.getenv(
        "MYBOTS_YOUTUBE_LIVE_PLAYLIST_URL",
        "https://www.youtube.com/playlist?list=PLt5yu3-wZAlSLRHmI1qNm0wjyVNWw1pCU",
    )
    playlist = await adapter.resolve(
        DownloadContext(
            uuid.uuid4(),
            playlist_url,
            playlist_url,
            "metadata_only",
        )
    )
    assert playlist.content_type == "collection" and playlist.collection_kind == "playlist"
    assert playlist.items

    replay_url = os.getenv("MYBOTS_YOUTUBE_LIVE_REPLAY_URL", "https://youtube.com/live/Q6mlhFO8p7o")
    replay = await adapter.resolve(DownloadContext(uuid.uuid4(), replay_url, replay_url, "video"))
    assert replay.content_type == "single"
    assert replay.items[0].metadata["was_live"] is True
    assert replay.items[0].metadata["is_live"] is False
    replay_spec = replay.items[0].variants[0].fetch_spec
    assert replay_spec is not None
    async with YtDlpFetchBackend(runner).stream(replay_spec) as response:
        replay_path = tmp_path / "replay.mp4"
        with replay_path.open("wb") as file:
            async for chunk in response.chunks:
                file.write(chunk)
        inspection = normalize_ffprobe(
            await MediaProbe("ffprobe").probe(replay_path), response.content_type
        )
        assert inspection.duration_ms and inspection.duration_ms > 0


@pytest.mark.live
async def test_real_ytdlp_timeout_terminates_process(tmp_path: Path) -> None:
    url = require_live_test_url()
    started = time.monotonic()
    with pytest.raises(RetryableJobError) as raised:
        await LifecycleTestRunner().run_test_command(
            ["--sleep-requests", "30", "--skip-download", "--dump-single-json", url],
            timeout_seconds=1,
            max_stdout=8 * 1024 * 1024,
            output_dir=tmp_path,
        )
    assert raised.value.code == "youtube_timeout"
    assert time.monotonic() - started < 8


@pytest.mark.live
async def test_real_ytdlp_cancellation_terminates_process(tmp_path: Path) -> None:
    url = require_live_test_url()
    task = asyncio.create_task(
        LifecycleTestRunner().run_test_command(
            ["--sleep-requests", "30", "--skip-download", "--dump-single-json", url],
            timeout_seconds=60,
            max_stdout=8 * 1024 * 1024,
            output_dir=tmp_path,
        )
    )
    await asyncio.sleep(0.5)
    started = time.monotonic()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - started < 8


@pytest.mark.live
async def test_real_ytdlp_cancellation_terminates_child(tmp_path: Path) -> None:
    url = require_live_test_url()
    child_pid_file = tmp_path / "child.pid"
    child_code = (
        f"import os,time;open({str(child_pid_file)!r},'w').write(str(os.getpid()));time.sleep(30)"
    )
    child_command = child_command_for_platform(sys.executable, child_code, windows=os.name == "nt")
    task = asyncio.create_task(
        LifecycleTestRunner().run_test_command(
            [
                "--no-playlist",
                "--format",
                "134+140",
                "--merge-output-format",
                "mp4",
                "--output",
                str(tmp_path / "media.%(ext)s"),
                "--exec",
                child_command,
                url,
            ],
            timeout_seconds=60,
            max_stdout=131072,
            output_dir=tmp_path,
            max_bytes=10_000_000,
        )
    )
    for _ in range(200):
        if child_pid_file.is_file():
            break
        if task.done():
            await task
        await asyncio.sleep(0.1)
    assert child_pid_file.is_file(), "yt-dlp never started its child process"
    child_pid = int(child_pid_file.read_text())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    if os.name == "nt":
        for _ in range(30):
            probe = await asyncio.to_thread(
                subprocess.run,
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    f"if (Get-Process -Id {child_pid} -ErrorAction SilentlyContinue) {{ exit 1 }}",
                ],
                check=False,
                capture_output=True,
            )
            if probe.returncode == 0:
                break
            await asyncio.sleep(0.1)
        else:
            pytest.fail("yt-dlp child process survived cancellation")
    else:

        def child_exited() -> bool:
            status_file = Path(f"/proc/{child_pid}/status")
            return not status_file.exists() or "State:\tZ" in status_file.read_text()

        for _ in range(30):
            if await asyncio.to_thread(child_exited):
                break
            await asyncio.sleep(0.1)
        else:
            pytest.fail("yt-dlp child process survived cancellation")
