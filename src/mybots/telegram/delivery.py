"""Pure Telegram delivery planning from available Media Core assets."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

DeliveryMethod = Literal["photo", "video", "audio", "document", "media_group"]


class TelegramPlanningError(ValueError):
    def __init__(self, message: str, code: str = "telegram_delivery_plan_invalid") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class TelegramDeliveryAsset:
    asset_id: str
    position: int
    media_kind: str
    mime_type: str | None = None
    filename: str = "file"
    size_bytes: int | None = None
    duration_seconds: int | None = None
    title: str | None = None
    performer: str | None = None


@dataclass(frozen=True, slots=True)
class TelegramDeliveryBatch:
    method: DeliveryMethod
    assets: tuple[TelegramDeliveryAsset, ...]


@dataclass(frozen=True, slots=True)
class TelegramDeliveryPlan:
    batches: tuple[TelegramDeliveryBatch, ...] = field(default_factory=tuple)


class TelegramDeliveryPlanner:
    """Maps media semantics to Bot API methods; gateway only executes this plan."""

    def __init__(self, *, max_upload_bytes: int | None = None) -> None:
        self._max_upload_bytes = max_upload_bytes

    def plan(self, assets: list[TelegramDeliveryAsset]) -> TelegramDeliveryPlan:
        ordered = sorted(assets, key=lambda asset: asset.position)
        if [asset.position for asset in ordered] != list(range(1, len(ordered) + 1)):
            raise TelegramPlanningError("asset positions must be contiguous starting at 1")
        for asset in ordered:
            if (
                self._max_upload_bytes is not None
                and asset.size_bytes
                and asset.size_bytes > self._max_upload_bytes
            ):
                raise TelegramPlanningError(
                    f"asset {asset.asset_id} exceeds configured Telegram upload limit",
                    "telegram_asset_too_large",
                )

        batches: list[TelegramDeliveryBatch] = []
        compatible: list[TelegramDeliveryAsset] = []
        compatible_bytes = 0

        def flush_compatible() -> None:
            nonlocal compatible, compatible_bytes
            if len(compatible) == 1:
                batches.append(
                    TelegramDeliveryBatch(self._single_method(compatible[0]), tuple(compatible))
                )
            elif compatible:
                for start in range(0, len(compatible), 10):
                    chunk = compatible[start : start + 10]
                    if len(chunk) == 1:
                        batches.append(
                            TelegramDeliveryBatch(self._single_method(chunk[0]), tuple(chunk))
                        )
                    else:
                        batches.append(TelegramDeliveryBatch("media_group", tuple(chunk)))
            compatible = []
            compatible_bytes = 0

        for asset in ordered:
            if self._is_visual(asset):
                size = asset.size_bytes or 0
                if compatible and (
                    len(compatible) == 10
                    or (
                        self._max_upload_bytes is not None
                        and compatible_bytes + size > self._max_upload_bytes
                    )
                ):
                    flush_compatible()
                compatible.append(asset)
                compatible_bytes += size
            else:
                flush_compatible()
                batches.append(TelegramDeliveryBatch(self._single_method(asset), (asset,)))
        flush_compatible()
        return TelegramDeliveryPlan(tuple(batches))

    @staticmethod
    def _is_visual(asset: TelegramDeliveryAsset) -> bool:
        return asset.media_kind in {
            "image",
            "video",
            "animation",
        } and not TelegramDeliveryPlanner._requires_document(asset)

    @staticmethod
    def _requires_document(asset: TelegramDeliveryAsset) -> bool:
        mime = asset.mime_type or ""
        if asset.media_kind == "image":
            return mime not in {"image/jpeg", "image/png", "image/webp"}
        if asset.media_kind == "video":
            return mime not in {"video/mp4", "video/quicktime", "video/webm"}
        if asset.media_kind == "audio":
            return mime not in {"audio/mpeg", "audio/mp4", "audio/x-m4a", "audio/aac"}
        return False

    def _single_method(self, asset: TelegramDeliveryAsset) -> DeliveryMethod:
        if self._requires_document(asset):
            return "document"
        mapping: dict[str, DeliveryMethod] = {
            "image": "photo",
            "video": "video",
            "audio": "audio",
        }
        return mapping.get(asset.media_kind, "document")
