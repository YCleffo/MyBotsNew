"""Authenticated range streaming, bounded previews and streaming ZIP output."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4
from zipfile import ZIP_STORED, ZipFile

from fastapi.responses import FileResponse, StreamingResponse
from PIL import Image, ImageOps
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.media.ffmpeg import FfmpegError, FfmpegRunner
from mybots.media.probe import LOCAL_FORMATS
from mybots.workspace.access import Actor
from mybots.workspace.assets import display_name
from mybots.workspace.contracts import Problem
from mybots.workspace.library import selected
from mybots.workspace.runtime import Workspace

_INLINE = frozenset(
    (
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/avif",
        "image/gif",
        "image/bmp",
        "audio/mp4",
        "audio/mpeg",
        "audio/ogg",
        "audio/wav",
        "audio/webm",
        "audio/aac",
        "audio/flac",
        "video/mp4",
        "video/webm",
        "video/ogg",
        "video/quicktime",
        "video/x-matroska",
    )
)
_thumbnails = asyncio.Semaphore(3)
_locks = [asyncio.Lock() for _ in range(64)]


@dataclass(frozen=True, slots=True)
class StoredFile:
    path: Path
    mime: str
    name: str
    kind: str


async def locate(
    db: AsyncSession,
    ws: Workspace,
    uid: UUID,
    asset: UUID,
    *,
    allow_private: bool = False,
    allow_trash: bool = False,
) -> StoredFile:
    row = (
        await db.execute(
            text("""
        SELECT storage_key,media_kind,title,mime_type,coalesce(original_name,filename) AS filename
        FROM gallery.library WHERE asset_id=:aid AND user_id=:uid
        AND (:safe OR NOT is_private) AND (:trash OR deleted_at IS NULL)
    """),
            {"aid": asset, "uid": uid, "safe": allow_private, "trash": allow_trash},
        )
    ).first()
    if not row:
        raise Problem("Файл недоступен.", 404)
    path = ws.storage.resolve_path(row.storage_key)
    if not await asyncio.to_thread(path.is_file):
        raise Problem("Файл отсутствует на диске.", 404)
    mime = (row.mime_type or "").split(";")[0].lower()
    if mime not in _INLINE:
        mime = "application/octet-stream"
    return StoredFile(path, mime, display_name(row.title, row.filename, mime), row.media_kind)


def _still(path: Path, target: Path) -> None:
    with Image.open(path, formats=["PNG", "JPEG", "WEBP", "AVIF", "GIF", "BMP"]) as im:
        if im.width * im.height > 64_000_000:
            raise ValueError("Image too large")
        im.thumbnail((600, 600))
        ImageOps.exif_transpose(im).convert("RGB").save(target, "JPEG", quality=83, optimize=True)


async def _thumbnail(ws: Workspace, file: StoredFile, asset: UUID) -> Path:
    if file.kind not in ("image", "animation", "video", "audio"):
        raise Problem("Нет миниатюры.", 404)
    cache = ws.storage.resolve_path(f"previews/{asset.hex[:2]}/{asset.hex}.jpg")
    async with _locks[asset.int % len(_locks)]:
        if await asyncio.to_thread(cache.is_file):
            return cache
        async with _thumbnails:
            await asyncio.to_thread(cache.parent.mkdir, parents=True, exist_ok=True)
            output = cache.with_name(uuid4().hex + ".jpg")
            try:
                if file.kind in ("image", "animation"):
                    await asyncio.to_thread(_still, file.path, output)
                else:
                    runner = FfmpegRunner(ws.ops.settings.media.ffmpeg_bin, timeout_seconds=18)
                    await runner.run(
                        [
                            "-loglevel",
                            "error",
                            "-y",
                            "-threads",
                            "2",
                            "-protocol_whitelist",
                            "file",
                            "-format_whitelist",
                            LOCAL_FORMATS,
                            "-i",
                            str(file.path),
                            "-frames:v",
                            "1",
                            "-an",
                            "-vf",
                            "scale=600:600:force_original_aspect_ratio=decrease",
                            "-q:v",
                            "4",
                            "-update",
                            "1",
                            str(output),
                        ],
                        output=output,
                    )
                await asyncio.to_thread(output.replace, cache)
            except (FfmpegError, ValueError, OSError, Image.DecompressionBombError) as exc:
                raise Problem("Нет миниатюры.", 404) from exc
            finally:
                await asyncio.to_thread(output.unlink, missing_ok=True)
    return cache


async def stream(
    db: AsyncSession,
    ws: Workspace,
    uid: UUID,
    asset: UUID,
    *,
    thumbnail: bool = False,
    download: bool = False,
    private: bool = False,
    trash: bool = False,
) -> FileResponse:
    file = await locate(db, ws, uid, asset, allow_private=private, allow_trash=trash)
    if thumbnail:
        path = await _thumbnail(ws, file, asset)
        return FileResponse(path, media_type="image/jpeg")
    if not download and file.mime not in _INLINE:
        raise Problem("Доступно только скачивание файла.", 415)
    return FileResponse(
        file.path,
        media_type=file.mime,
        filename=file.name,
        content_disposition_type="attachment" if download else "inline",
    )


class _Blocks:
    """Non-seekable zipfile sink with one bounded block in memory."""

    def __init__(self) -> None:
        self.buffer = bytearray()

    def write(self, data: bytes) -> int:
        self.buffer.extend(data)
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.buffer.clear()

    def take(self) -> bytes:
        data = bytes(self.buffer)
        self.buffer.clear()
        return data


def _zip(files: list[StoredFile]) -> Iterator[bytes]:
    sink = _Blocks()
    with ZipFile(sink, "w", ZIP_STORED, allowZip64=True) as archive:
        for i, file in enumerate(files, 1):
            with (
                file.path.open("rb") as src,
                archive.open(f"{i:03} {file.name}", "w", force_zip64=True) as dest,
            ):
                while data := src.read(512 * 1024):
                    dest.write(data)
                    yield sink.take()
    yield sink.take()


async def archive(
    db: AsyncSession, ws: Workspace, actor: Actor, ids: list[UUID]
) -> StreamingResponse:
    selected_files = await selected(db, actor, ids)
    files = [await locate(db, ws, actor.id, file.id) for file in selected_files]
    return StreamingResponse(
        _zip(files),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="mybots.zip"'},
    )
