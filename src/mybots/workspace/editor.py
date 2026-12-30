"""Build deterministic FFmpeg graphs from validated edits, never from free-form filters."""

from __future__ import annotations

import asyncio
from pathlib import Path

from mybots.media.ffmpeg import FfmpegRunner
from mybots.media.probe import LOCAL_FORMATS
from mybots.media.video import Mode, VideoEngine, h264
from mybots.media.video_note import VideoNoteEncoder
from mybots.workspace.contracts import FileKind, Problem, Render

EXTENSION = {
    "audio": ".m4a",
    "video": ".mp4",
    "remux": ".mp4",
    "video_note": ".mp4",
    "image": ".jpg",
}


def validate_render(edit: Render, kind: FileKind, duration: int | None, audio: bool) -> None:
    if kind not in ("audio", "video", "animation", "image"):
        raise Problem("Редактор работает с видео, аудио и изображениями.")
    if edit.kind == "audio" and (edit.mute or not audio):
        raise Problem("Аудиодорожка не найдена.")
    if kind == "audio" and edit.kind != "audio":
        raise Problem("Аудиофайл можно экспортировать в M4A.")
    if kind in ("image", "animation") and (edit.kind != "image" or edit.segments):
        raise Problem("Для фото доступен экспорт JPEG.")
    if edit.kind == "video_note" and (
        len(edit.segments) > 1 or any(s.end - s.start > 60.001 for s in edit.segments)
    ):
        raise Problem("Для кружочка нужен один фрагмент длительностью до минуты.")
    if edit.kind == "remux" and edit.segments:
        raise Problem("При перепаковке сохраняется вся запись.")
    if edit.kind in ("remux", "video_note") and (
        edit.speed != 1
        or edit.volume != 1
        or any(edit.equalizer)
        or edit.mute
        or edit.rotate
        or edit.crop != "original"
        or edit.quality != "original"
    ):
        raise Problem("Для эффектов сначала сохраните отредактированное видео.")
    if duration and any(
        s.start * 1000 >= duration or s.end * 1000 > duration + 200 for s in edit.segments
    ):
        raise Problem("Фрагмент выходит за пределы записи.")
    if sum(s.end - s.start for s in edit.segments) > 86400:
        raise Problem("Запись длиннее суток.")


def _video(edit: Render) -> list[str]:
    filters: list[str] = []
    if edit.speed != 1:
        filters.append(f"setpts=(PTS-STARTPTS)/{edit.speed:g}")
    if edit.rotate:
        filters.extend(
            {90: ["transpose=clock"], 180: ["hflip", "vflip"], 270: ["transpose=cclock"]}[
                edit.rotate
            ]
        )
    if edit.crop != "original":
        aspect = {"square": "1", "portrait": "9/16", "wide": "16/9"}[edit.crop]
        filters.append(
            f"crop=w='trunc(min(iw,ih*({aspect}))/2)*2':h='trunc(min(ih,iw/({aspect}))/2)*2'"
        )
    if edit.quality != "original":
        size = int(edit.quality)
        filters.append(
            f"scale=w='min(iw,{size * 2})':h='min(ih,{size})':force_original_aspect_ratio=decrease:force_divisible_by=2"
        )
    filters.extend(["pad=ceil(iw/2)*2:ceil(ih/2)*2", "setsar=1"])
    return filters


def _audio(edit: Render) -> list[str]:
    filters: list[str] = []
    if edit.speed != 1:
        filters.append(f"atempo={edit.speed:g}")
    if edit.volume != 1:
        filters.append(f"volume={edit.volume:g}")
    for hz, gain in zip((60, 250, 1000, 4000, 12000), edit.equalizer, strict=True):
        if gain:
            filters.append(f"equalizer=f={hz}:t=o:w=1:g={gain:g}")
    return filters or ["anull"]


def arguments(
    source: Path, output: Path, edit: Render, has_audio: bool, limit: int, mode: Mode = "cpu"
) -> list[str]:
    args = [
        "-loglevel",
        "error",
        "-nostats",
        "-y",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        LOCAL_FORMATS,
        "-threads",
        "3",
        "-filter_complex_threads",
        "2",
    ]
    if edit.kind == "image" and edit.segments:
        args += ["-ss", str(edit.segments[0].start)]
    args += ["-i", str(source), "-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn"]
    if edit.kind == "remux":
        args += ["-map", "0:V:0", "-map", "0:a:0?", "-c", "copy"]
    elif edit.kind == "image":
        args += [
            "-map",
            "0:V:0",
            "-an",
            "-vf",
            ",".join(_video(edit)),
            "-q:v",
            "2",
            "-frames:v",
            "1",
            "-update",
            "1",
        ]
    else:
        video = edit.kind == "video"
        audio = has_audio and not edit.mute
        graph: list[str] = []
        vin, ain = "0:V:0", "0:a:0"
        if edit.segments:
            pieces: list[str] = []
            for i, cut in enumerate(edit.segments):
                times = f"start={cut.start:.4f}:end={cut.end:.4f}"
                if video:
                    graph.append(f"[{vin}]trim={times},setpts=PTS-STARTPTS[v{i}]")
                    pieces.append(f"[v{i}]")
                if audio:
                    graph.append(f"[{ain}]atrim={times},asetpts=PTS-STARTPTS[a{i}]")
                    pieces.append(f"[a{i}]")
            concat = f"concat=n={len(edit.segments)}:v={int(video)}:a={int(audio)}"
            graph.append(
                "".join(pieces) + concat + ("[vc]" if video else "") + ("[ac]" if audio else "")
            )
            vin, ain = "vc", "ac"
        if video:
            graph.append(f"[{vin}]" + ",".join(_video(edit)) + "[vout]")
        if audio:
            graph.append(f"[{ain}]" + ",".join(_audio(edit)) + "[aout]")
        args += ["-filter_complex", ";".join(graph)]
        if video:
            args += ["-map", "[vout]", *h264("nvenc" if mode == "cuda" else mode)]
        if audio:
            args += ["-map", "[aout]", "-c:a", "aac", "-b:a", "192k"]
    if edit.kind != "image":
        args += ["-movflags", "+faststart"]
    return [*args, "-fs", str(limit + 1), str(output)]


async def render(
    source: Path,
    output: Path,
    edit: Render,
    has_audio: bool,
    limit: int,
    ffmpeg_bin: str,
    ffprobe_bin: str,
    video: VideoEngine | None = None,
) -> None:
    if edit.kind == "video_note":
        part = edit.segments[0] if edit.segments else None
        await VideoNoteEncoder(ffmpeg_bin, ffprobe_bin, video=video).encode(
            source,
            output,
            start_seconds=part.start if part else 0,
            duration_seconds=min(60, part.end - part.start) if part else 60,
        )
        return
    runner = FfmpegRunner(ffmpeg_bin, timeout_seconds=1800)
    if edit.kind == "video" and video:
        await video.edit(
            runner,
            source,
            output,
            lambda mode: arguments(source, output, edit, has_audio, limit, mode),
        )
    else:
        await runner.run(arguments(source, output, edit, has_audio, limit), output=output)
    if (
        not await asyncio.to_thread(output.is_file)
        or not 0 < (await asyncio.to_thread(output.stat)).st_size <= limit
    ):
        raise Problem("Результат превышает лимит размера. Выберите более короткий отрезок.")
