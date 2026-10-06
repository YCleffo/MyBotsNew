"""Small dependency-free image header inspector."""

from __future__ import annotations

import struct
from pathlib import Path

from mybots.media.probe import MediaInspectionResult


class ImageProbe:
    def probe(self, path: Path) -> dict[str, int | str]:
        with path.open("rb") as file:
            header = file.read(32)
        if header.startswith(b"\x89PNG\r\n\x1a\n"):
            return {
                "format": "png",
                "width": struct.unpack(">I", header[16:20])[0],
                "height": struct.unpack(">I", header[20:24])[0],
            }
        if header[:3] == b"GIF":
            return {
                "format": "gif",
                "width": struct.unpack("<H", header[6:8])[0],
                "height": struct.unpack("<H", header[8:10])[0],
            }
        if header[:2] == b"\xff\xd8":
            with path.open("rb") as file:
                file.read(2)
                while True:
                    marker = file.read(2)
                    if len(marker) < 2:
                        break
                    length = int.from_bytes(file.read(2), "big")
                    if marker[1] in range(0xC0, 0xC4):
                        data = file.read(5)
                        return {
                            "format": "jpeg",
                            "height": int.from_bytes(data[1:3], "big"),
                            "width": int.from_bytes(data[3:5], "big"),
                        }
                    file.seek(length - 2, 1)
        raise ValueError("unsupported or corrupt image")

    def inspect(self, path: Path, mime_type: str | None = None) -> MediaInspectionResult:
        result = self.probe(path)
        return MediaInspectionResult(
            mime_type=mime_type or f"image/{result['format']}",
            container=str(result["format"]),
            width=int(result["width"]),
            height=int(result["height"]),
            raw_probe=dict(result),
        )
