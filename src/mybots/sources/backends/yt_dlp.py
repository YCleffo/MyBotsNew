"""Isolated, bounded yt-dlp subprocess acquisition shared by source adapters."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import re
import signal
import sys
import tempfile
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.sources.fetch import FetchSpec
from mybots.storage.http import StreamResponse


def _classified_failure(stderr: bytes) -> Exception:
    message = stderr.decode("utf-8", errors="replace").lower()
    if any(term in message for term in ("po token", "po-token", "pot required")):
        return PermanentJobError("YouTube format requires a token", "youtube_token_required")
    if any(
        term in message for term in ("sign in", "login", "cookies", "private video", "members-only")
    ):
        return PermanentJobError("YouTube authentication is required", "youtube_auth_required")
    if any(
        term in message
        for term in (
            "timed out",
            "connection",
            "http error 403",
            "http error 429",
            "http error 5",
        )
    ):
        return RetryableJobError("YouTube is temporarily unavailable", "youtube_temporary_error")
    if any(
        term in message
        for term in ("unavailable", "deleted", "geo-restricted", "not available in your country")
    ):
        return PermanentJobError("YouTube video is unavailable", "youtube_unavailable")
    if any(
        term in message for term in ("requested format is not available", "no video formats found")
    ):
        return PermanentJobError(
            "YouTube media format is unavailable", "youtube_format_unavailable"
        )
    return RetryableJobError("YouTube acquisition failed temporarily", "youtube_temporary_error")


class YtDlpRunner:
    def __init__(
        self,
        *,
        metadata_timeout: int = 60,
        download_timeout: int = 3600,
        cookies_file: Path | None = None,
        js_runtime: str = "node",
        python: str = sys.executable,
    ) -> None:
        self.metadata_timeout = metadata_timeout
        self.download_timeout = download_timeout
        self.cookies_file = cookies_file
        if js_runtime not in {"node", "deno"}:
            raise ValueError("unsupported yt-dlp JavaScript runtime")
        self.js_runtime = js_runtime
        self.python = python

    async def _terminate(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        if os.name == "nt":
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/PID",
                str(process.pid),
                "/T",
                "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
        else:
            os.killpg(process.pid, signal.SIGKILL)
        await process.wait()

    async def _run(
        self,
        args: list[str],
        *,
        timeout_seconds: int,
        max_stdout: int,
        output_dir: Path | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        command = [
            self.python,
            "-m",
            "yt_dlp",
            "--no-config",
            "--no-cache-dir",
            "--no-colors",
            "--js-runtimes",
            self.js_runtime,
        ]
        if self.cookies_file is not None:
            command += ["--cookies", str(self.cookies_file)]
        command += args
        kwargs: dict[str, Any] = (
            {"creationflags": 0x00000200} if os.name == "nt" else {"start_new_session": True}
        )
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(output_dir) if output_dir else None,
            **kwargs,
        )

        async def bounded_read(stream: asyncio.StreamReader | None, limit: int) -> bytes:
            assert stream is not None
            chunks: list[bytes] = []
            size = 0
            while chunk := await stream.read(65536):
                size += len(chunk)
                if size > limit:
                    raise PermanentJobError(
                        "yt-dlp output exceeded its limit", "youtube_output_limit"
                    )
                chunks.append(chunk)
            return b"".join(chunks)

        async def monitor() -> None:
            if output_dir is None or max_bytes is None:
                return
            monitored_dir = output_dir
            while process.returncode is None:

                def sizes() -> list[int]:
                    return [p.stat().st_size for p in monitored_dir.rglob("*") if p.is_file()]

                file_sizes = await asyncio.to_thread(sizes)
                # A merged video briefly coexists with its video and audio inputs.
                # Bound each file and the combined temporary footprint separately.
                if any(size > max_bytes for size in file_sizes) or sum(file_sizes) > max_bytes * 3:
                    raise PermanentJobError("YouTube asset is too large", "youtube_asset_too_large")
                await asyncio.sleep(0.1)

        try:
            stdout, stderr, _done, _monitor = await asyncio.wait_for(
                asyncio.gather(
                    bounded_read(process.stdout, max_stdout),
                    bounded_read(process.stderr, 131072),
                    process.wait(),
                    monitor(),
                ),
                timeout=timeout_seconds,
            )
            if process.returncode:
                raise _classified_failure(stderr)
            return stdout
        except TimeoutError as exc:
            raise RetryableJobError("YouTube operation timed out", "youtube_timeout") from exc
        finally:
            termination = asyncio.create_task(self._terminate(process))
            try:
                await asyncio.shield(termination)
            except asyncio.CancelledError:
                await termination
                raise

    async def extract(self, url: str, *, playlist_end: int | None = None) -> dict[str, Any]:
        args = ["--dump-single-json", "--skip-download"]
        if playlist_end is None:
            args.append("--no-playlist")
        else:
            args += ["--yes-playlist", "--ignore-errors", "--playlist-end", str(playlist_end)]
        args.append(url)
        with tempfile.TemporaryDirectory(prefix="mybots-ytdlp-meta-") as directory:
            output = await self._run(
                args,
                timeout_seconds=self.metadata_timeout,
                max_stdout=8 * 1024 * 1024,
                output_dir=Path(directory),
            )
        try:
            parsed = json.loads(output)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise PermanentJobError("Invalid YouTube metadata", "youtube_metadata_invalid") from exc
        if not isinstance(parsed, dict):
            raise PermanentJobError("Invalid YouTube metadata", "youtube_metadata_invalid")
        return cast(dict[str, Any], parsed)

    async def download(
        self,
        url: str,
        *,
        mode: str,
        output_dir: Path,
        max_bytes: int,
        format_selector: str | None = None,
    ) -> Path:
        formats = {
            "video": "bestvideo[vcodec^=avc1][ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/bestvideo+bestaudio/best",
            "audio": "bestaudio[ext=m4a]/bestaudio",
        }
        if mode not in {*formats, "thumbnail"}:
            raise PermanentJobError("Unsupported acquisition mode", "youtube_action_unsupported")
        if format_selector is not None and not all(
            re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", part) for part in format_selector.split("+")
        ):
            raise PermanentJobError("Invalid format selection", "youtube_fetch_invalid")
        args = ["--no-playlist", "--output", str(output_dir / "media.%(ext)s")]
        if mode == "thumbnail":
            args += ["--skip-download", "--write-thumbnail", "--convert-thumbnails", "jpg"]
        else:
            args += ["--format", format_selector or formats[mode], "--max-filesize", str(max_bytes)]
            if mode == "video":
                args += ["--merge-output-format", "mp4"]
        args.append(url)
        await self._run(
            args,
            timeout_seconds=self.download_timeout,
            max_stdout=131072,
            output_dir=output_dir,
            max_bytes=max_bytes,
        )

        def find_files() -> list[Path]:
            return [
                p
                for p in output_dir.iterdir()
                if p.is_file() and not p.name.endswith((".part", ".ytdl", ".temp"))
            ]

        files = await asyncio.to_thread(find_files)
        if len(files) != 1:
            raise PermanentJobError(
                "YouTube produced no single media asset", "youtube_format_unavailable"
            )
        if files[0].stat().st_size > max_bytes:
            raise PermanentJobError("YouTube asset is too large", "youtube_asset_too_large")
        return files[0]


class YtDlpFetchBackend:
    key = "yt_dlp"

    def __init__(self, runner: YtDlpRunner) -> None:
        self.runner = runner

    @asynccontextmanager
    async def stream(self, spec: FetchSpec) -> AsyncGenerator[StreamResponse]:
        mode = spec.metadata.get("acquisition_mode")
        if mode not in {"video", "audio", "thumbnail"} or spec.max_bytes is None:
            raise PermanentJobError("Invalid yt-dlp fetch specification", "youtube_fetch_invalid")
        with tempfile.TemporaryDirectory(prefix="mybots-ytdlp-media-") as directory:
            path = await self.runner.download(
                spec.locator,
                mode=mode,
                output_dir=Path(directory),
                max_bytes=spec.max_bytes,
                format_selector=spec.metadata.get("format_selector"),
            )

            async def chunks() -> AsyncIterator[bytes]:
                with path.open("rb") as file:
                    while data := await asyncio.to_thread(file.read, 65536):
                        yield data

            yield StreamResponse(
                spec.locator,
                200,
                mimetypes.guess_type(path.name)[0],
                path.stat().st_size,
                chunks(),
            )
