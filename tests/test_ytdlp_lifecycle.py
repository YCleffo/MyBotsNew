"""Real yt-dlp process lifecycle using a local silent WAV, without external services."""

from __future__ import annotations

import asyncio
import os
import shlex
import subprocess
import sys
import time
import wave
from pathlib import Path

import pytest

from mybots.sources.access.models import SourceAccessFailure, SourceAccessFailureKind
from mybots.sources.backends.yt_dlp import YtDlpRunner, YtDlpTimeoutError
from mybots.sources.youtube.classifier import classify_youtube_error


def local_recording(tmp_path: Path) -> str:
    path = tmp_path / "input.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 8000, 0, "NONE", ""))
        stream.writeframes(bytes(16000))
    return path.as_uri()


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


async def test_real_ytdlp_timeout_terminates_process(tmp_path: Path) -> None:
    url = local_recording(tmp_path)
    started = time.monotonic()
    with pytest.raises(YtDlpTimeoutError) as raised:
        await LifecycleTestRunner().run_test_command(
            ["--enable-file-urls", "--sleep-interval", "30", url],
            timeout_seconds=1,
            max_stdout=8 * 1024 * 1024,
            output_dir=tmp_path,
        )
    assert raised.value.timeout_seconds == 1
    failure = classify_youtube_error(raised.value)
    assert isinstance(failure, SourceAccessFailure)
    assert failure.kind == SourceAccessFailureKind.NETWORK and failure.retryable
    assert time.monotonic() - started < 8


async def test_real_ytdlp_cancellation_terminates_process(tmp_path: Path) -> None:
    url = local_recording(tmp_path)
    task = asyncio.create_task(
        LifecycleTestRunner().run_test_command(
            ["--enable-file-urls", "--sleep-interval", "30", url],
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


async def test_real_ytdlp_cancellation_terminates_child(tmp_path: Path) -> None:
    url = local_recording(tmp_path)
    child_pid_file = tmp_path / "child.pid"
    child_code = (
        f"import os,time;open({str(child_pid_file)!r},'w').write(str(os.getpid()));time.sleep(30)"
    )
    child_command = child_command_for_platform(sys.executable, child_code, windows=os.name == "nt")
    task = asyncio.create_task(
        LifecycleTestRunner().run_test_command(
            [
                "--no-playlist",
                "--enable-file-urls",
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
