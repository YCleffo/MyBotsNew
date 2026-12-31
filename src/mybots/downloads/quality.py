"""Video presets use the short edge so portrait and landscape clips behave alike."""

from enum import StrEnum
from typing import Literal

ShortEdge = Literal[360, 720, 1080]


class VideoQuality(StrEnum):
    SMALL = "small"
    MEDIUM = "medium"
    HIGH = "high"
    MAX = "max"

    @property
    def edge(self) -> ShortEdge | None:
        match self:
            case VideoQuality.SMALL:
                return 360
            case VideoQuality.MEDIUM:
                return 720
            case VideoQuality.HIGH:
                return 1080
            case VideoQuality.MAX:
                return None

    def rank(self, width: object, height: object) -> tuple[int, int]:
        """Pick the largest fitting rendition, then the smallest oversized one."""
        edge = min(
            (int(v) for v in (width, height) if isinstance(v, (float, int)) and 0 < v < 1_000_000),
            default=0,
        )
        if not edge:
            return (0, 0)
        if self.edge is not None and edge > self.edge:
            return (1, -edge)
        return (2, edge)

    def variant(self, base: str) -> str:
        if self == VideoQuality.MAX:
            return base
        stem, dot, extension = base.partition(".")
        return f"{stem}_{self.value}{dot}{extension}"

    @classmethod
    def stored(cls, value: object) -> "VideoQuality":
        # Jobs created before presets were introduced used the highest rendition.
        return cls(value) if isinstance(value, str) else cls.MAX
