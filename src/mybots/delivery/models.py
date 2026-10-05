"""Transport-neutral delivery group domain models."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID


def _empty_metadata() -> dict[str, Any]:
    return {}


@dataclass(frozen=True, slots=True)
class DeliveryItem:
    asset_id: UUID
    position: int
    caption: str | None = None
    metadata: dict[str, Any] = field(default_factory=_empty_metadata)


@dataclass(frozen=True, slots=True)
class DeliveryGroup:
    id: UUID
    target_kind: str
    kind: str
    items: list[DeliveryItem]


def plan_telegram_media_groups(group: DeliveryGroup, *, max_items: int = 10) -> list[DeliveryGroup]:
    """Split ordered assets into Telegram-compatible batches."""
    if max_items < 1:
        raise ValueError("max_items must be positive")
    ordered = sorted(group.items, key=lambda item: item.position)
    if [item.position for item in ordered] != list(range(1, len(ordered) + 1)):
        raise ValueError("delivery item positions must be contiguous")
    return [
        DeliveryGroup(
            id=group.id,
            target_kind=group.target_kind,
            kind=group.kind,
            items=ordered[start : start + max_items],
        )
        for start in range(0, len(ordered), max_items)
    ]
