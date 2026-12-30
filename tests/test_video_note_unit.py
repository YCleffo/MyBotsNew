"""Local video note checks use generated frames and a silent audio stream."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from mybots.media.ffmpeg import FfmpegRunner, ProcessResult
from mybots.media.video_note import MAX_BYTES, VideoNoteEncoder, VideoNoteError


def _ffmpeg(*args: str) -> bytes:
    return subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", *args],
        capture_output=True,
        check=True,
        timeout=30,
    ).stdout


def test_selects_center_square_and_start_of_requested_segment(tmp_path: Path) -> None:
    source = tmp_path / "Исходник с пробелами.mp4"
    output = tmp_path / "notes" / "clip.mp4"
    # First second is red, second second is blue in the central square only.
    _ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "color=red:s=480x160:r=10:d=2,drawbox=x=160:y=0:w=160:h=160:c=blue:t=fill:enable='gte(t,1)'",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=48000:cl=stereo:d=2",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        str(source),
    )
    note = asyncio.run(
        VideoNoteEncoder().encode(source, output, start_seconds=1, duration_seconds=0.5)
    )
    assert note.mime_type == "video/mp4" and note.video_codec == "h264"
    assert note.width == note.height == 640
    assert note.audio_codec == "aac" and note.pixel_format == "yuv420p"
    assert note.duration_ms == 500
    assert note.raw_probe and "filename" not in note.raw_probe["format"]
    content = output.read_bytes()
    assert 0 < len(content) <= MAX_BYTES
    assert content.index(b"moov") < content.index(b"mdat")
    pixel = _ffmpeg(
        "-i",
        str(output),
        "-frames:v",
        "1",
        "-vf",
        "scale=1:1",
        "-pix_fmt",
        "rgb24",
        "-f",
        "rawvideo",
        "pipe:1",
    )
    red, _, blue = pixel
    assert red < 20 and blue > 220


def test_short_silent_vertical_video_and_out_of_bounds_seek(tmp_path: Path) -> None:
    source = tmp_path / "source.mkv"
    output = tmp_path / "empty.tmp"
    output.touch()
    _ffmpeg("-f", "lavfi", "-i", "color=s=160x240:d=1", "-c:v", "libx264", str(source))
    encoder = VideoNoteEncoder()
    note = asyncio.run(encoder.encode(source, output))
    assert note.audio_codec is None
    assert note.duration_ms == 1000
    assert note.width == note.height == 640
    with pytest.raises(VideoNoteError):
        asyncio.run(encoder.encode(source, tmp_path / "late.mp4", start_seconds=2))
    assert not (tmp_path / "late.mp4").exists()


def test_rejects_audio_only_without_exposing_subprocess_data(tmp_path: Path) -> None:
    source = tmp_path / "private_filename.m4a"
    output = tmp_path / "output.mp4"
    _ffmpeg("-f", "lavfi", "-i", "anullsrc=d=0.25", "-c:a", "aac", str(source))
    with pytest.raises(VideoNoteError) as caught:
        asyncio.run(VideoNoteEncoder().encode(source, output))
    assert source.name not in str(caught.value)
    assert not output.exists()
    assert source.is_file()


@pytest.mark.parametrize(
    ("start", "duration"), [(-1, 3), (0, 0), (0, 61), (0, float("nan")), (float("inf"), 5)]
)
def test_rejects_invalid_intervals(tmp_path: Path, start: float, duration: float) -> None:
    with pytest.raises(VideoNoteError, match="кружочка"):
        asyncio.run(
            VideoNoteEncoder().encode(
                tmp_path / "a", tmp_path / "b", start_seconds=start, duration_seconds=duration
            )
        )


def test_never_overwrites_existing_media(tmp_path: Path) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        asyncio.run(VideoNoteEncoder().encode(source, source))
    assert source.read_bytes() == b"original"


def test_retry_oversized_result_without_truncating_segment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "a"
    output = tmp_path / "b"
    source.write_bytes(b"original")
    rates: list[int] = []

    async def oversize(
        self: FfmpegRunner, args: list[str], *, output: Path | None = None
    ) -> ProcessResult:
        assert output is not None and "-fs" not in args
        assert float(args[args.index("-t") + 1]) == 60
        rates.append(int(args[args.index("-maxrate") + 1].removesuffix("k")))
        await asyncio.to_thread(output.write_bytes, bytes(MAX_BYTES + 1))
        return ProcessResult(0, "")

    monkeypatch.setattr(FfmpegRunner, "run", oversize)
    with pytest.raises(VideoNoteError, match="12 МиБ"):
        asyncio.run(VideoNoteEncoder().encode(source, output))
    assert len(rates) == 2 and rates[0] > rates[1]
    assert not output.exists()


def test_cancelled_encode_cleans_partial_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source"
    output = tmp_path / "note"
    source.write_bytes(b"original")

    async def cancel(
        self: FfmpegRunner, args: list[str], *, output: Path | None = None
    ) -> ProcessResult:
        assert output is not None
        await asyncio.to_thread(output.write_bytes, b"unfinished")
        raise asyncio.CancelledError

    monkeypatch.setattr(FfmpegRunner, "run", cancel)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(VideoNoteEncoder().encode(source, output))
    assert not output.exists()
