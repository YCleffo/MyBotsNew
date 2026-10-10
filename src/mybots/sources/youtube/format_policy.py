"""Choose a bounded YouTube format from yt-dlp metadata."""

from __future__ import annotations

import re
from typing import Any, cast

from mybots.core.errors import PermanentJobError

_FORMAT_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class YouTubeFormatPolicy:
    @staticmethod
    def select(info: dict[str, Any], mode: str, max_bytes: int) -> str | None:
        raw = info.get("formats")
        if not isinstance(raw, list):
            return None
        values: list[dict[str, Any]] = []
        for value in cast(list[Any], raw):
            if not isinstance(value, dict):
                continue
            row = cast(dict[str, Any], value)
            identifier = row.get("format_id")
            if isinstance(identifier, str) and _FORMAT_ID.fullmatch(identifier):
                values.append(row)

        def size(value: dict[str, Any]) -> int | None:
            for key in ("filesize", "filesize_approx"):
                amount = value.get(key)
                if isinstance(amount, (int, float)) and amount > 0:
                    return int(amount)
            return None

        def audio_only(value: dict[str, Any]) -> bool:
            return value.get("acodec") not in (None, "none") and value.get("vcodec") in (
                None,
                "none",
            )

        def has_video(value: dict[str, Any]) -> bool:
            return value.get("vcodec") not in (None, "none")

        audio = [
            value
            for value in values
            if audio_only(value) and (size(value) or max_bytes + 1) <= max_bytes
        ]
        audio.sort(
            key=lambda value: (
                value.get("ext") == "m4a",
                str(value.get("acodec", "")).startswith("mp4a"),
                value.get("abr") or 0,
            ),
            reverse=True,
        )
        if mode == "audio":
            if audio:
                return str(audio[0]["format_id"])
            if any(audio_only(value) and size(value) is None for value in values):
                return None
            raise PermanentJobError("YouTube audio exceeds size limit", "youtube_asset_too_large")

        candidates: list[tuple[tuple[int, int, int, int, int], str]] = []
        for video in values:
            if not has_video(video):
                continue
            video_size = size(video)
            if video_size is None:
                continue
            if video.get("acodec") not in (None, "none"):
                sounds: list[dict[str, Any] | None] = [None]
            else:
                sounds = list(audio)
            for sound in sounds:
                sound_size = size(sound) if sound is not None else 0
                if sound_size is None or video_size + sound_size > max_bytes:
                    continue
                compatible = (
                    video.get("ext") == "mp4"
                    and str(video.get("vcodec", "")).startswith("avc1")
                    and (sound is None or sound.get("ext") == "m4a")
                )
                # Resolution is the primary quality axis (prevents downranking higher resolutions).
                # At the same resolution, direct HTTPS is preferred over HLS (m3u8),
                # followed by Telegram container compatibility (H264/MP4) and bitrate (tbr).
                score = (
                    int(video.get("height") or 0),
                    int(
                        video.get("protocol") == "https"
                        and (sound is None or sound.get("protocol") == "https")
                    ),
                    int(compatible),
                    int(video.get("tbr") or 0),
                    -video_size - sound_size,
                )
                selector = str(video["format_id"])
                if sound is not None:
                    selector += "+" + str(sound["format_id"])
                candidates.append((score, selector))
        if candidates:
            return max(candidates)[1]
        if any(has_video(value) and size(value) is None for value in values):
            return None
        raise PermanentJobError("YouTube video exceeds size limit", "youtube_asset_too_large")
