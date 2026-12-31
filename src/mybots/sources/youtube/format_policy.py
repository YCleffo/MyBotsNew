"""Choose a bounded YouTube format from yt-dlp metadata."""

from __future__ import annotations

import re
from typing import Any, cast

from mybots.core.errors import PermanentJobError
from mybots.downloads.quality import VideoQuality

_FORMAT_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class YouTubeFormatPolicy:
    @staticmethod
    def select(
        info: dict[str, Any], mode: str, max_bytes: int, quality: VideoQuality = VideoQuality.MEDIUM
    ) -> str | None:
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

        # An unknown size is common for streaming formats. The downloader still
        # enforces the byte limit while fetching and after merging both streams.
        audio.extend(value for value in values if audio_only(value) and size(value) is None)
        silent = not any(value.get("acodec") not in (None, "none") for value in values)
        candidates: list[tuple[tuple[int, ...], str]] = []
        for video in values:
            if not has_video(video):
                continue
            video_size = size(video)
            if silent or video.get("acodec") not in (None, "none"):
                sounds: list[dict[str, Any] | None] = [None]
            else:
                sounds = list(audio)
            for sound in sounds:
                sound_size = size(sound) if sound is not None else 0
                known_bytes = (video_size or 0) + (sound_size or 0)
                if known_bytes > max_bytes:
                    continue
                compatible = (
                    video.get("ext") == "mp4"
                    and str(video.get("vcodec", "")).startswith("avc1")
                    and (sound is None or sound.get("ext") == "m4a")
                )
                # Native short-edge fit comes first. Prefer direct playable MP4
                # at equal resolution to avoid a merge or a second video encode.
                score = (
                    *quality.rank(video.get("width"), video.get("height")),
                    int(
                        video.get("protocol") == "https"
                        and (sound is None or sound.get("protocol") == "https")
                    ),
                    int(compatible),
                    int(sound is None),
                    int(video_size is not None and sound_size is not None),
                    int(video.get("tbr") or 0),
                    int((sound or {}).get("abr") or 0),
                    -known_bytes,
                )
                selector = str(video["format_id"])
                if sound is not None:
                    selector += "+" + str(sound["format_id"])
                candidates.append((score, selector))
        if candidates:
            return max(candidates)[1]
        raise PermanentJobError("YouTube video exceeds size limit", "youtube_asset_too_large")
