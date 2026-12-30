"""Link Telegram results to the submitting user's source, never to a media CDN."""

from __future__ import annotations

import html
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Nullable, select
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.core.presentation import source_caption
from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.media import MediaAssetRow, MediaOriginRow
from mybots.db.models.sources import SourceRow
from mybots.sources.bookmarks import SERVICES


@dataclass(frozen=True, slots=True)
class SourceLink:
    url: str
    label: str

    @property
    def caption(self) -> str:
        return source_caption(self.url, self.label)

    def messages(self, body: str) -> Iterator[str]:
        # Split before escaping so neither HTML entities nor the anchor can be cut.
        for start in range(0, max(1, len(body)), 3500):
            chunk = body[start : start + 3500]
            yield self.caption + ("\n" + html.escape(chunk) if chunk else "")


def request_link(item: DownloadRequestItemRow, source: SourceRow | None) -> SourceLink:
    url = item.original_url
    if source and source.adapter_key in SERVICES and item.normalized_url:
        url = item.normalized_url
    return SourceLink(url, source.title if source else "Сайт")


async def asset_links(
    db: AsyncSession, user_id: UUID, assets: Sequence[UUID], request_id: UUID | None = None
) -> dict[UUID, SourceLink]:
    """Recover the source for a replay or derivative, including reused assets."""
    origin = (
        select(DownloadRequestItemRow.id)
        .select_from(MediaOriginRow)
        .join(DownloadRequestItemRow, DownloadRequestItemRow.id == MediaOriginRow.request_item_id)
        .join(DownloadRequestRow, DownloadRequestRow.id == DownloadRequestItemRow.request_id)
        .where(
            MediaOriginRow.media_item_id == MediaAssetRow.media_item_id,
            DownloadRequestRow.user_id == user_id,
            DownloadRequestItemRow.status == "completed",
        )
        .order_by(DownloadRequestRow.created_at.desc(), DownloadRequestItemRow.position)
        .correlate(MediaAssetRow)
        .limit(1)
    )
    if request_id is not None:
        origin = origin.where(DownloadRequestRow.id == request_id)
    query = (
        select(MediaAssetRow.id, DownloadRequestItemRow, Nullable(SourceRow))
        .select_from(MediaAssetRow)
        .join(DownloadRequestItemRow, DownloadRequestItemRow.id == origin.scalar_subquery())
        .outerjoin(SourceRow, SourceRow.id == DownloadRequestItemRow.source_id)
        .where(MediaAssetRow.id.in_(assets))
    )
    return {aid: request_link(item, source) for aid, item, source in await db.execute(query)}


async def failure_text(
    db: AsyncSession, request_id: UUID | None, reason: str, *, partial: bool = False
) -> str:
    if request_id is None:
        return reason
    query = (
        select(DownloadRequestItemRow, Nullable(SourceRow))
        .outerjoin(SourceRow, SourceRow.id == DownloadRequestItemRow.source_id)
        .where(DownloadRequestItemRow.request_id == request_id)
        .order_by(DownloadRequestItemRow.position)
    )
    if partial:
        query = query.where(DownloadRequestItemRow.status != "completed")
    lines = [reason]
    for item, source in await db.execute(query):
        link = request_link(item, source)
        lines.append(link.caption)
    return "\n".join(lines)
