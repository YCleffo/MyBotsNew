"""Files from the browser, Telegram and editor use the same inspection and publishing path."""

from __future__ import annotations

import asyncio
import re
import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import UUID, uuid4

from PIL import Image
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.media.probe import MediaInspectionResult, MediaProbe, MediaProbeError, normalize_ffprobe
from mybots.media.repository import MediaRepository
from mybots.workspace.access import Actor, user_lock
from mybots.workspace.contracts import FileKind, Problem, Result, Upload, UploadStart
from mybots.workspace.library import require_list
from mybots.workspace.runtime import Workspace

CHUNK = 4 * 1024 * 1024
FREE_RESERVE = 2 * 1024**3
_probes = asyncio.Semaphore(2)
_IMAGES = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
    "GIF": "image/gif",
    "AVIF": "image/avif",
    "BMP": "image/bmp",
}
_AUDIO = {
    "mp3": "audio/mpeg",
    "ogg": "audio/ogg",
    "flac": "audio/flac",
    "wav": "audio/wav",
    "aac": "audio/aac",
    "mov": "audio/mp4",
    "matroska": "audio/webm",
    "asf": "audio/x-ms-wma",
    "amr": "audio/amr",
    "aiff": "audio/aiff",
}
_VIDEO = {
    "mov": "video/mp4",
    "matroska": "video/webm",
    "avi": "video/x-msvideo",
    "asf": "video/x-ms-asf",
    "mpegts": "video/mp2t",
    "mpeg": "video/mpeg",
    "flv": "video/x-flv",
    "ogg": "video/ogg",
}
_EXT = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/ogg": ".ogg",
    "audio/wav": ".wav",
    "audio/flac": ".flac",
}


def clean_name(name: str) -> str:
    return (
        re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*\u202a-\u202e\u2066-\u2069]', "_", name).strip(" .")[:220]
        or "file"
    )


def display_name(title: str, filename: str, mime: str | None) -> str:
    extension = Path(clean_name(filename)).suffix
    if not re.fullmatch(r"\.[\w]{1,7}", extension):
        extension = _EXT.get(mime or "", "")
    name = clean_name(title)[:210]
    return name if name.lower().endswith(extension.lower()) else name + extension


@dataclass(frozen=True, slots=True)
class Inspected:
    kind: FileKind
    info: MediaInspectionResult


def _image(path: Path) -> Inspected | None:
    try:
        with Image.open(path, formats=list(_IMAGES)) as img:
            if img.width * img.height > 64_000_000 or img.format not in _IMAGES:
                return None
            animated = bool(getattr(img, "is_animated", False))
            data = MediaInspectionResult(
                mime_type=_IMAGES[img.format],
                width=img.width,
                height=img.height,
                container=img.format.lower(),
                video_codec=img.format.lower(),
            )
            img.verify()
            return Inspected("animation" if animated else "image", data)
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return None


async def inspect_file(ws: Workspace, path: Path) -> Inspected:
    async with _probes:
        picture = await asyncio.to_thread(_image, path)
        if picture:
            return picture
        try:
            raw = await MediaProbe(ws.ops.settings.media.ffprobe_bin, timeout_seconds=25).probe(
                path, local_media=True
            )
            details = normalize_ffprobe(raw)
            container = details.container or ""
            playable_video = any(
                s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
                for s in raw.get("streams", [])
            )
            if (
                details.video_codec
                and playable_video
                and container in _VIDEO
                and ((details.width or 0) * (details.height or 0) <= 64_000_000)
            ):
                return Inspected(
                    "video", replace(details, mime_type=_VIDEO[container], raw_probe=None)
                )
            if details.audio_codec and container in _AUDIO:
                return Inspected(
                    "audio",
                    replace(details, mime_type=_AUDIO[container], video_codec=None, raw_probe=None),
                )
        except (MediaProbeError, ValueError, OverflowError):
            pass
    return Inspected("document", MediaInspectionResult(mime_type="application/octet-stream"))


async def quota(
    db: AsyncSession, ws: Workspace, actor: Actor, amount: int, *, reserve_disk: bool = True
) -> None:
    cfg = ws.ops.settings.webapp
    if amount < 1 or amount > cfg.upload_max_bytes:
        raise Problem("Файл пуст или превышает лимит загрузки.", 413)
    usage = (
        await db.execute(
            text("""
        SELECT coalesce((SELECT sum(size_bytes) FROM gallery.library WHERE user_id=:uid AND
            origin IN ('upload','import','edit')),0) +
          coalesce(sum(size_bytes) FILTER(WHERE user_id=:uid),0) AS used,
          coalesce(sum(size_bytes-received),0) AS reserved,
          count(*) FILTER(WHERE user_id=:uid) AS pending
        FROM gallery.uploads WHERE expires_at>now() AND asset_id IS NULL
    """),
            {"uid": actor.id},
        )
    ).one()
    if usage.used + amount > cfg.user_quota_bytes:
        raise Problem("Превышен лимит личного хранилища. Освободите место в корзине.", 413)
    if reserve_disk:
        free = (await asyncio.to_thread(shutil.disk_usage, ws.storage.temp_root)).free
        if usage.pending >= 12 or free < amount + usage.reserved + FREE_RESERVE:
            raise Problem(
                "Недостаточно свободного места или слишком много незавершённых загрузок.", 507
            )


async def publish(
    db: AsyncSession,
    ws: Workspace,
    actor: Actor,
    path: Path,
    name: str,
    origin: str,
    *,
    folder: UUID | None = None,
    source_job: UUID | None = None,
    inspected: Inspected | None = None,
    upload_id: UUID | None = None,
) -> UUID:
    """The server chooses every path. Neither the title nor the file suffix enters an argv path."""
    actor.check()
    name = clean_name(name)
    file = inspected or await inspect_file(ws, path)
    await user_lock(db, actor.id)
    await require_list(db, actor.id, folder, "folder")
    if upload_id is None:
        await quota(db, ws, actor, (await asyncio.to_thread(path.stat)).st_size, reserve_disk=False)
    mid = source_job or upload_id or uuid4()
    if source_job:
        existing = await db.scalar(
            text("SELECT asset_id FROM gallery.entries WHERE user_id=:uid AND media_item_id=:job"),
            {"uid": actor.id, "job": source_job},
        )
        if existing:
            return existing
    await db.execute(
        text("""
        INSERT INTO media.media_items(id,kind,title,duration_ms)
        VALUES(:mid,:kind,:title,:duration)
    """),
        {"mid": mid, "kind": file.kind, "title": name, "duration": file.info.duration_ms},
    )
    repo = MediaRepository()
    key = f"library/{actor.id.hex}/{mid.hex}/original"
    asset = await repo.reserve_asset(db, mid, "original", key, "original", "original", file.kind)
    asset.filename = name
    await db.flush()
    stored = await asyncio.to_thread(ws.storage.finalize, path, key)
    await repo.mark_asset_available(
        db,
        asset.id,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        mime_type=file.info.mime_type,
        inspection=file.info,
    )
    await db.execute(
        text("""
        INSERT INTO gallery.entries(id,user_id,media_item_id,asset_id,folder_id,original_name,origin)
        VALUES(gen_random_uuid(),:uid,:mid,:aid,:folder,:name,:origin)
    """),
        {
            "uid": actor.id,
            "mid": mid,
            "aid": asset.id,
            "folder": folder,
            "name": name,
            "origin": origin,
        },
    )
    return asset.id


def staging(ws: Workspace, key: UUID) -> Path:
    return ws.storage.temp_root / f"upload-{key.hex}.part"


async def start_upload(db: AsyncSession, ws: Workspace, actor: Actor, item: UploadStart) -> Upload:
    await user_lock(db, actor.id)
    await require_list(db, actor.id, item.folder, "folder")
    # Serialize the global free-space check and reservation across different owners.
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtext('gallery.uploads.reserve'))"))
    await quota(db, ws, actor, item.size)
    key = uuid4()
    await db.execute(
        text("""
        INSERT INTO gallery.uploads(id,user_id,name,size_bytes,folder_id,expires_at)
        VALUES(:key,:uid,:name,:size,:folder,now()+interval '24 hours')
    """),
        {
            "uid": actor.id,
            "key": key,
            "name": clean_name(item.name),
            "size": item.size,
            "folder": item.folder,
        },
    )
    return Upload(id=key, size=item.size, received=0, asset=None)


async def upload_state(db: AsyncSession, actor: Actor, key: UUID) -> Upload:
    row = (
        (
            await db.execute(
                text("""SELECT id,received,size_bytes AS size,asset_id AS asset
        FROM gallery.uploads WHERE user_id=:uid AND id=:key AND expires_at>now()"""),
                {"uid": actor.id, "key": key},
            )
        )
        .mappings()
        .one_or_none()
    )
    if not row:
        raise Problem("Сеанс загрузки истёк. Выберите файл заново.", 404)
    return Upload.model_validate(row)


def _append(path: Path, offset: int, chunk: bytes) -> None:
    with path.open("r+b" if path.exists() else "wb") as stream:
        if stream.seek(0, 2) < offset:
            raise Problem("Временный файл недоступен. Начните загрузку заново.", 410)
        stream.seek(offset)
        stream.write(chunk)
        stream.truncate()


async def append(
    db: AsyncSession, ws: Workspace, actor: Actor, key: UUID, offset: int, chunk: bytes
) -> Upload:
    if not 0 < len(chunk) <= CHUNK:
        raise Problem("Неверный размер фрагмента.", 413)
    await user_lock(db, actor.id)
    row = (
        await db.execute(
            text("""
        SELECT name,received,size_bytes,folder_id,asset_id FROM gallery.uploads
        WHERE id=:key AND user_id=:uid AND expires_at>now() FOR UPDATE
    """),
            {"key": key, "uid": actor.id},
        )
    ).one_or_none()
    if row is None:
        raise Problem("Сеанс загрузки истёк.", 404)
    received = offset + len(chunk)
    if row.asset_id or offset != row.received or received > row.size_bytes:
        raise Problem("Проверьте позицию загрузки.", 409, "wrong_offset")
    path = staging(ws, key)
    # A crash between atomic file publication and the DB commit leaves the last
    # committed offset intact. Recover only this unfinished upload's own file.
    if offset and not await asyncio.to_thread(path.exists):
        original = ws.storage.resolve_path(f"library/{actor.id.hex}/{key.hex}/original")
        if await asyncio.to_thread(original.is_file):
            await asyncio.to_thread(original.replace, path)
        else:
            raise Problem("Временный файл недоступен. Начните загрузку заново.", 410)
    await asyncio.to_thread(_append, path, offset, chunk)
    asset = None
    if received == row.size_bytes:
        asset = await publish(
            db, ws, actor, path, row.name, "upload", folder=row.folder_id, upload_id=key
        )
    await db.execute(
        text("""UPDATE gallery.uploads SET received=:received,asset_id=:asset,
        expires_at=now()+interval '24 hours' WHERE id=:key"""),
        {"key": key, "received": received, "asset": asset},
    )
    return Upload(id=key, size=row.size_bytes, received=received, asset=asset)


async def _remove_unfinished(ws: Workspace, uid: UUID, key: UUID) -> None:
    await asyncio.to_thread(staging(ws, key).unlink, missing_ok=True)
    # An interrupted commit can leave the upload here instead of staging.
    original = ws.storage.resolve_path(f"library/{uid.hex}/{key.hex}/original")
    await asyncio.to_thread(original.unlink, missing_ok=True)


async def discard(db: AsyncSession, ws: Workspace, actor: Actor, key: UUID) -> Result:
    deleted = await db.scalar(
        text("""DELETE FROM gallery.uploads WHERE user_id=:uid AND id=:key
        AND asset_id IS NULL RETURNING id"""),
        {"uid": actor.id, "key": key},
    )
    if deleted:
        await _remove_unfinished(ws, actor.id, key)
    return Result(message="Загрузка отменена")


async def cleanup(ws: Workspace) -> None:
    async with ws.sessions.begin() as db:
        expired = (
            await db.execute(
                text(
                    "DELETE FROM gallery.uploads WHERE expires_at<now() RETURNING id,user_id,asset_id"
                )
            )
        ).all()
        await db.execute(text("DELETE FROM auth.links WHERE expires_at<now()-interval '1 day'"))
        await db.execute(
            text("DELETE FROM auth.webapp_sessions WHERE expires_at<now()-interval '2 days'")
        )
    for key, uid, asset in expired:
        if asset is None:
            await _remove_unfinished(ws, uid, key)
