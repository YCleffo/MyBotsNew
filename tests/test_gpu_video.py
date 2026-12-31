"""Deterministic CPU fallbacks and a real local WebSocket roundtrip, no NVIDIA required."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from aiohttp import ClientSession, ClientWebSocketResponse, WSServerHandshakeError
from aiohttp.test_utils import TestServer
from pydantic import SecretStr, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.config import MediaSettings
from mybots.media import helper
from mybots.media.ffmpeg import FfmpegError, FfmpegRunner, ProcessResult
from mybots.media.gpu_worker import endpoint, idle_sample, serve
from mybots.media.helper import MAX_TRANSFER, ROUTE, PcCoordinator, receive_file
from mybots.media.iphone import prepare_apple_media
from mybots.media.probe import MediaInspectionResult, normalize_ffprobe
from mybots.media.video import VideoEngine, VideoTask, cuda_input
from mybots.media.video_note import VideoNoteEncoder
from mybots.storage.service import StorageService
from mybots.telegram.commands import ParsedCommand
from mybots.telegram.workspace_commands import handle_admin
from mybots.workspace.access import Actor
from mybots.workspace.contracts import Policy, Preferences, Problem

NOTE = VideoTask(kind="note", duration=0.5)
CLIP = MediaInspectionResult(video_codec="h264", pixel_format="yuv420p", width=1920, height=1080)


def test_acceleration_eligibility() -> None:
    args = cuda_input(CLIP, square=True)
    assert args and "h264_cuvid" in args and "0x0x420x420" in args and "640x640" in args
    for extra in ({"sample_aspect_ratio": "4:3"}, {"side_data_list": [{"rotation": 90}]}):
        raw = {"streams": [{"codec_type": "video", **extra}]}
        assert cuda_input(replace(CLIP, raw_probe=raw), square=True) is None
    assert cuda_input(replace(CLIP, pixel_format="yuv420p10le"), square=False) is None
    assert "h264_nvenc" in NOTE.arguments(Path("a"), Path("b"), "nvenc")
    assert "libx264" in NOTE.arguments(Path("a"), Path("b"), "cpu")


async def test_cpu_mode_and_strict_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts: list[str] = []

    async def unavailable(binary: str) -> bool:
        attempts.append(binary)
        return False

    monkeypatch.setattr("mybots.media.video.nvenc_available", unavailable)
    assert not (await VideoEngine.create(MediaSettings(preferred_video_backend="cpu"), 1)).nvenc
    assert not attempts
    assert not (await VideoEngine.create(MediaSettings(), 1)).nvenc
    with pytest.raises(RuntimeError, match="MEDIA_REQUIRE_GPU"):
        await VideoEngine.create(MediaSettings(require_gpu=True), 1)
    assert len(attempts) == 2


async def sample(root: Path) -> Path:
    source = root / "input.mp4"
    await FfmpegRunner().run(
        ["-f", "lavfi", "-i", "color=c=green:s=480x320:d=1:r=30", "-c:v", "libx264", str(source)]
    )
    return source


@pytest.mark.parametrize("sound", ["aac", "pcm_s16le"])
async def test_compatible_video_is_copied_from_mkv_without_a_gpu(
    tmp_path: Path, sound: str
) -> None:
    source = tmp_path / "source.mkv"
    runner = FfmpegRunner()
    await runner.run(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=320x240:d=1",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=d=1",
            "-c:v",
            "libx264",
            "-c:a",
            sound,
            str(source),
        ]
    )
    # A disabled encoder with strict GPU requirements makes any video transcode fail.
    engine = VideoEngine(required=True)
    inspection = normalize_ffprobe(await engine.probe.probe(source))
    out = await prepare_apple_media(
        source,
        "video",
        inspection,
        ffmpeg=runner,
        storage=StorageService(tmp_path),
        max_bytes=1024 * 1024,
        video=engine,
    )
    assert out
    info = normalize_ffprobe(await engine.probe.probe(out))
    assert info.video_codec == "h264" and info.audio_codec == "aac"
    assert info.container in {"mov", "mp4"} and info.width == 320 and info.height == 240
    content = await asyncio.to_thread(out.read_bytes)
    assert content.index(b"moov") < content.index(b"mdat")


async def test_decode_retry_and_encoder_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await sample(tmp_path)
    calls: list[str] = []

    async def run(
        self: FfmpegRunner, args: list[str], *, output: Path | None = None
    ) -> ProcessResult:
        assert output and not await asyncio.to_thread(output.exists)
        if "h264_nvenc" in args:
            calls.append("cuda" if "-hwaccel" in args else "nvenc")
            await asyncio.to_thread(output.write_bytes, b"incomplete")
            raise FfmpegError("device busy")
        calls.append("cpu")
        return ProcessResult(0, "")

    monkeypatch.setattr(FfmpegRunner, "run", run)
    out = tmp_path / "out.mp4"
    await VideoEngine(nvenc=True).run(FfmpegRunner(), source, out, NOTE)
    assert calls == ["cuda", "nvenc", "cpu"]
    calls.clear()
    with pytest.raises(FfmpegError):
        await VideoEngine(nvenc=True, required=True).run(FfmpegRunner(), source, out, NOTE)
    assert calls == ["cuda", "nvenc"] and not out.exists()


def test_only_bounded_local_jobs_and_idle_card() -> None:
    assert idle_sample("19, 2048, 0, 0")
    for s in ["20, 9000, 0, 0", "2, 2047, 0, 0", "0, 3000, 10, 0", "0, 5000, 0, 12", "N/A"]:
        assert not idle_sample(s)
    for extra in ({"duration": 61}, {"args": ["-i", "url"]}, {"source": "a"}, {"rate": -2}):
        with pytest.raises(ValidationError):
            VideoTask.model_validate({"kind": "note", **extra})
    assert endpoint("wss://private.example/") == "wss://private.example" + ROUTE
    for url in ("ws://host", "wss://user@host", "wss://host/?secret"):
        with pytest.raises(ValueError):
            endpoint(url)


async def test_owner_only_and_hour_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = MagicMock()
    ws.pc = PcCoordinator(SecretStr(secrets.token_hex(32)))
    ws.video.nvenc = False
    now = 20.0
    monkeypatch.setattr(helper, "monotonic", lambda: now)
    actor = Actor(
        uuid4(),
        1,
        "owner",
        None,
        True,
        False,
        True,
        Preferences(),
        Policy(maintenance=False, approval_required=False, audio_archive=False, log_level=0),
        False,
        False,
        None,
    )
    async with AsyncSession() as db:
        with pytest.raises(Problem, match="Недостаточно прав"):
            await handle_admin(db, actor, ws, ParsedCommand("/pc_on", ""))
        actor = replace(actor, owner=True)
        assert "выключена" in (
            await handle_admin(db, actor, ws, ParsedCommand("/pc_status", "")) or ""
        )
        assert "60 мин" in (await handle_admin(db, actor, ws, ParsedCommand("/pc_60", "")) or "")
        now += 3600
        assert "выключена" in (
            await handle_admin(db, actor, ws, ParsedCommand("/pc_status", "")) or ""
        )


@asynccontextmanager
async def connection() -> AsyncGenerator[tuple[PcCoordinator, ClientWebSocketResponse]]:
    token = secrets.token_hex(32)
    pc = PcCoordinator(SecretStr(token))
    async with TestServer(pc.application()) as server, ClientSession() as session:
        url = server.make_url(ROUTE)
        with pytest.raises(WSServerHandshakeError) as err:
            await session.ws_connect(url)
        assert err.value.status == 401
        headers = {"Authorization": "Bearer " + token}
        async with session.ws_connect(url, headers=headers) as ws:
            yield pc, ws


async def test_consent_stale_and_busy_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 100.0
    monkeypatch.setattr(helper, "monotonic", lambda: now)
    async with connection() as (pc, ws):

        async def ping(state: str = "idle") -> str:
            await ws.send_str(state)
            return await ws.receive_str()

        assert await ping() == "pause"
        assert not await pc.offer(NOTE, tmp_path / "a", tmp_path / "b")
        pc.command("/pc_auto")
        for _ in range(3):
            assert await ping() == "check"
            assert "ожидание" in pc.command("/pc_status")
            now += 5
        await ping()
        assert "готов" in pc.command("/pc_status")
        now += 8
        assert not await pc.offer(NOTE, tmp_path / "a", tmp_path / "b")
        pc.command("/pc_on")
        await ping("busy")
        assert not await pc.offer(NOTE, tmp_path / "a", tmp_path / "b")
        pc.command("/pc_off")
        assert await ping() == "pause"


async def wait_for_status(pc: PcCoordinator, text: str) -> None:
    for _ in range(500):
        if text in pc.command("/pc_status"):
            return
        await asyncio.sleep(0.01)
    pytest.fail(f"Expected {text}, got {pc.command('/pc_status')}")


async def test_worker_returns_valid_note_without_local_encoder(tmp_path: Path) -> None:
    async def available() -> bool:
        return True

    source = await sample(tmp_path)
    async with connection() as (pc, ws):
        pc.command("/pc_60")
        client = asyncio.create_task(serve(ws, VideoEngine(), available, interval=0.02))
        try:
            async with asyncio.timeout(15):
                await wait_for_status(pc, "готов")
                info = await VideoNoteEncoder(
                    "no-local-encoder", video=VideoEngine(helper=pc)
                ).encode(source, tmp_path / "out.mp4", duration_seconds=0.5)
                assert info.duration_ms == 500 and info.width == info.height == 640
        finally:
            client.cancel()
            await asyncio.gather(client, return_exceptions=True)
    assert not await asyncio.to_thread(lambda: list(tmp_path.glob("mybots-pc-*")))


@pytest.mark.parametrize("failure", ["disconnect", "disable", "invalid", "oversize"])
async def test_interruption_falls_back_once(tmp_path: Path, failure: str) -> None:
    source = await sample(tmp_path)
    out = tmp_path / "out.mp4"
    async with connection() as (pc, ws), asyncio.timeout(15):
        pc.command("/pc_on")
        await ws.send_str("idle")
        assert await ws.receive_str() == "check"
        engine = VideoEngine(helper=pc)
        job = asyncio.create_task(engine.run(FfmpegRunner(), source, out, NOTE))
        await wait_for_status(pc, "обработка")
        assert not await pc.offer(NOTE, source, out)
        await ws.send_str("idle")
        assert VideoTask.model_validate_json(await ws.receive_str()) == NOTE
        await receive_file(ws, tmp_path / "pc-in", MAX_TRANSFER)
        if failure == "disable":
            pc.command("/pc_off")
        elif failure == "invalid":
            await ws.send_str("3")
            await ws.send_bytes(b"bad")
        elif failure == "oversize":
            await ws.send_str(str(MAX_TRANSFER + 1))
        else:
            await ws.close()
        await job
        info = normalize_ffprobe(await engine.probe.probe(out))
        assert info.duration_ms == 500 and info.width == info.height == 640
    assert not await asyncio.to_thread(lambda: list(tmp_path.glob("mybots-pc-*")))


async def test_ready_mp4_skips_processing_only_when_it_fits(tmp_path: Path) -> None:
    runner = FfmpegRunner()
    engine = VideoEngine()
    path = tmp_path / "fast.mp4"
    await runner.run(
        [
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=800x450:r=5:d=1",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=d=1",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(path),
        ]
    )
    info = normalize_ffprobe(await engine.probe.probe(path), "video/mp4")
    storage = StorageService(tmp_path)
    assert (
        await prepare_apple_media(
            path,
            "video",
            info,
            ffmpeg=runner,
            storage=storage,
            video=engine,
            max_bytes=1024 * 1024,
            short_edge=720,
        )
        is None
    )
    resized = await prepare_apple_media(
        path,
        "video",
        info,
        ffmpeg=runner,
        storage=storage,
        video=engine,
        max_bytes=1024 * 1024,
        short_edge=360,
    )
    assert resized
    actual = normalize_ffprobe(await engine.probe.probe(resized))
    assert (actual.width, actual.height, actual.audio_codec) == (640, 360, "aac")
