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
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from mybots.core.errors import PermanentJobError
from mybots.downloads.quality import VideoQuality
from mybots.sources.access.models import AuthProfileRef, SourceAuthPolicy
from mybots.sources.fetch import FetchSpec
from mybots.storage.http import StreamResponse

if TYPE_CHECKING:
    from mybots.sources.access.pool import CookieProfileRegistry
    from mybots.sources.access.service import SourceAccessService


class YtDlpError(Exception):
    """Base error for yt-dlp backend execution."""


class YtDlpExecutionError(YtDlpError):
    """Raised when yt-dlp returns a non-zero exit code with captured stderr."""

    def __init__(self, message: str, returncode: int, stderr: str) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr


class YtDlpTimeoutError(YtDlpError):
    """Raised when a yt-dlp subprocess exceeds the configured timeout."""

    def __init__(self, timeout_seconds: int) -> None:
        super().__init__(f"yt-dlp operation timed out after {timeout_seconds} seconds")
        self.timeout_seconds = timeout_seconds


class YtDlpOutputLimitError(YtDlpError):
    """Raised when stdout/stderr streams exceed configured buffer limits."""

    def __init__(self, limit_bytes: int) -> None:
        super().__init__(f"yt-dlp output exceeded limit of {limit_bytes} bytes")
        self.limit_bytes = limit_bytes


class YtDlpAssetTooLargeError(YtDlpError):
    """Raised when downloading files exceed the disk size bound."""

    def __init__(self, max_bytes: int) -> None:
        super().__init__(f"yt-dlp downloaded asset footprint exceeded {max_bytes} bytes")
        self.max_bytes = max_bytes


class YtDlpRunner:
    def __init__(
        self,
        *,
        metadata_timeout: int = 60,
        download_timeout: int = 3600,
        js_runtime: str = "node",
        python: str = sys.executable,
    ) -> None:
        self.metadata_timeout = metadata_timeout
        self.download_timeout = download_timeout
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
        cookies_file: Path | None = None,
        public_source: str | None = None,
    ) -> bytes:
        command = [self.python, "-m"]
        if public_source is not None:
            if cookies_file is not None:
                raise ValueError("Public sources cannot use a cookie file")
            command += ["mybots.sources.public_video.worker", public_source]
        else:
            command.append("yt_dlp")
        command += [
            "--no-config",
            "--no-cache-dir",
            "--no-colors",
            "--no-geo-bypass",
            "--js-runtimes",
            self.js_runtime,
        ]
        if cookies_file is not None:
            command += ["--cookies", str(cookies_file)]
        command += args
        kwargs: dict[str, Any] = (
            {"creationflags": 0x00000200} if os.name == "nt" else {"start_new_session": True}
        )
        if public_source is not None:
            kwargs["env"] = {
                k: v
                for k, v in os.environ.items()
                if k.upper() in {"PATH", "LANG", "LC_ALL", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR"}
            }
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(output_dir) if output_dir else None,
            **kwargs,
        )

        async def bounded_read(stream: asyncio.StreamReader | None, limit: int) -> bytes:
            if stream is None:
                raise YtDlpExecutionError("Subprocess stream is unavailable", 1, "")
            chunks: list[bytes] = []
            size = 0
            while chunk := await stream.read(65536):
                size += len(chunk)
                if size > limit:
                    raise YtDlpOutputLimitError(limit)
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
                    raise YtDlpAssetTooLargeError(max_bytes)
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
                err_text = stderr.decode("utf-8", errors="replace")
                raise YtDlpExecutionError(
                    f"yt-dlp failed with exit code {process.returncode}",
                    process.returncode,
                    err_text,
                )
            return stdout
        except TimeoutError as exc:
            raise YtDlpTimeoutError(timeout_seconds) from exc
        finally:
            termination = asyncio.create_task(self._terminate(process))
            try:
                await asyncio.shield(termination)
            except asyncio.CancelledError:
                await termination
                raise

    async def extract(
        self,
        url: str,
        *,
        playlist_end: int | None = None,
        cookies_file: Path | None = None,
        extractors: tuple[str, ...] = (),
        allow_missing_formats: bool = False,
        public_source: str | None = None,
        flat_playlist: bool = False,
    ) -> dict[str, Any]:
        if public_source is not None and (extractors or playlist_end is not None):
            raise ValueError("Public sources use the catalog extractor and post limits")
        args = ["--dump-single-json", "--skip-download"]
        if flat_playlist:
            args.append("--flat-playlist")
        if extractors:
            # Leave retries to the queue and its shared source cooldown.
            args += [
                "--use-extractors",
                ",".join(extractors),
                "--extractor-retries",
                "0",
                "--retries",
                "0",
            ]
        if allow_missing_formats:
            args.append("--ignore-no-formats-error")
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
                cookies_file=cookies_file,
                public_source=public_source,
            )
        try:
            parsed = json.loads(output)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise YtDlpExecutionError("Invalid metadata JSON", 1, str(exc)) from exc
        if not isinstance(parsed, dict):
            raise YtDlpExecutionError("Invalid metadata JSON object", 1, "")
        return cast(dict[str, Any], parsed)

    async def download(
        self,
        url: str,
        *,
        mode: str,
        output_dir: Path,
        max_bytes: int,
        format_selector: str | None = None,
        video_quality: VideoQuality = VideoQuality.MEDIUM,
        cookies_file: Path | None = None,
        public_source: str | None = None,
        public_item: tuple[int, str] | None = None,
    ) -> Path:
        formats = {
            "video": "bv*+ba/b/bv",
            "audio": "bestaudio[ext=m4a]/bestaudio",
        }
        if mode not in {*formats, "thumbnail"}:
            raise YtDlpExecutionError(f"Unsupported acquisition mode {mode}", 1, "")
        if format_selector is not None and not all(
            re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", part) for part in format_selector.split("+")
        ):
            raise YtDlpExecutionError("Invalid format selector", 1, "")
        args = ["--no-playlist", "--output", str(output_dir / "media.%(ext)s")]
        if public_source is not None:
            if public_item is None or not re.fullmatch(r"[\w.-]{1,128}", public_item[1], re.ASCII):
                raise ValueError("Invalid public media ID")
            index, identifier = public_item
            args += [
                "--playlist-items",
                str(index),
                "--match-filters",
                f"!is_live & live_status!=?is_upcoming & availability=?public & id='{identifier}'",
            ]
            if mode == "audio":
                formats["audio"] += "/best"
                args += ["--extract-audio", "--audio-format", "m4a"]
            elif mode == "thumbnail":
                args.append("--ignore-no-formats-error")
        if mode == "thumbnail":
            args += ["--skip-download", "--write-thumbnail", "--convert-thumbnails", "jpg"]
        else:
            if mode == "video" and format_selector is None:
                # yt-dlp's res sort uses the shorter side, including portrait video.
                res = f"res:{video_quality.edge}" if video_quality.edge else "res"
                args += [
                    "--format-sort-force",
                    "--format-sort",
                    f"{res},proto:https,vcodec:h264,hasaud,ext:mp4:m4a",
                ]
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
            cookies_file=cookies_file,
            public_source=public_source,
        )

        def find_files() -> list[Path]:
            return [
                p
                for p in output_dir.iterdir()
                if p.is_file() and not p.name.endswith((".part", ".ytdl", ".temp"))
            ]

        files = await asyncio.to_thread(find_files)
        if len(files) != 1:
            raise YtDlpExecutionError("yt-dlp produced no single media asset", 1, "")
        if files[0].stat().st_size > max_bytes:
            raise YtDlpAssetTooLargeError(max_bytes)
        return files[0]


def local_media_response(locator: str, path: Path) -> StreamResponse:
    async def chunks() -> AsyncIterator[bytes]:
        with path.open("rb") as file:
            while data := await asyncio.to_thread(file.read, 65536):
                yield data

    return StreamResponse(
        locator, 200, mimetypes.guess_type(path.name)[0], path.stat().st_size, chunks()
    )


class YtDlpFetchBackend:
    key = "yt_dlp"

    def __init__(
        self,
        runner: YtDlpRunner,
        cookie_registry: CookieProfileRegistry | None = None,
        source_access: SourceAccessService | None = None,
        failure_classifier: Callable[[Exception, bool], Exception] | None = None,
    ) -> None:
        self.runner = runner
        self.cookie_registry = cookie_registry
        self.source_access = source_access
        self.failure_classifier = failure_classifier

    @asynccontextmanager
    async def stream(self, spec: FetchSpec) -> AsyncGenerator[StreamResponse]:
        mode = spec.metadata.get("acquisition_mode")
        if mode not in {"video", "audio", "thumbnail"} or spec.max_bytes is None:
            raise PermanentJobError("Invalid yt-dlp fetch specification", "youtube_fetch_invalid")
        selector = spec.metadata.get("format_selector")
        if selector is not None and not isinstance(selector, str):
            raise PermanentJobError("Invalid yt-dlp format selector", "youtube_fetch_invalid")

        with tempfile.TemporaryDirectory(prefix="mybots-ytdlp-media-") as directory:

            async def _do_download(cookies_file: Path | None) -> Path:
                if spec.max_bytes is None:
                    raise PermanentJobError("Invalid max_bytes", "invalid_max_bytes")
                try:
                    return await self.runner.download(
                        spec.locator,
                        mode=mode,
                        output_dir=Path(directory),
                        max_bytes=spec.max_bytes,
                        format_selector=selector,
                        video_quality=spec.video_quality,
                        cookies_file=cookies_file,
                    )
                except Exception as exc:
                    if self.failure_classifier is None:
                        raise
                    raise self.failure_classifier(exc, cookies_file is not None) from exc

            if spec.source_key is not None and self.source_access is not None:
                path, _ = await self.source_access.execute_access(
                    spec.source_key,
                    SourceAuthPolicy.ANONYMOUS_ONLY
                    if spec.auth_profile is None
                    else SourceAuthPolicy.COOKIE_POOL_ONLY,
                    _do_download,
                    persist_source_cooldown=True,
                    preferred_profile_id=spec.auth_profile.profile_id
                    if spec.auth_profile
                    else None,
                )
            elif spec.auth_profile is not None and self.cookie_registry is not None:
                try:
                    async with self.cookie_registry.lease_profile(
                        spec.auth_profile
                    ) as temp_cookies:
                        path = await _do_download(temp_cookies)
                except (FileNotFoundError, RuntimeError):
                    # Safely fallback to next eligible profile in pool
                    profiles = await self.cookie_registry.get_profiles_for_source(
                        spec.auth_profile.source_key
                    )
                    fallback = next(
                        (
                            p
                            for p in profiles
                            if p.profile_id != spec.auth_profile.profile_id and p.is_usable
                        ),
                        None,
                    )
                    if fallback is not None:
                        ref = AuthProfileRef(spec.auth_profile.source_key, fallback.profile_id)
                        async with self.cookie_registry.lease_profile(ref) as temp_cookies:
                            path = await _do_download(temp_cookies)
                    else:
                        raise
            else:
                path = await _do_download(None)

            yield local_media_response(spec.locator, path)
