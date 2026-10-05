"""Small, deterministic compatibility planner for media processing."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class ProcessingPlan(StrEnum):
    PASSTHROUGH = "PASSTHROUGH"
    REMUX = "REMUX"
    TRANSCODE = "TRANSCODE"
    COMPOSE = "COMPOSE"


@dataclass(frozen=True, slots=True)
class TargetFormat:
    container: str
    video_codec: str | None = None
    audio_codec: str | None = None
    width: int | None = None
    height: int | None = None


def choose_plan(
    *,
    source_container: str | None,
    source_video_codec: str | None,
    source_audio_codec: str | None,
    target: TargetFormat,
    compose: bool = False,
) -> ProcessingPlan:
    if compose:
        return ProcessingPlan.COMPOSE
    codecs_match = (
        (target.video_codec is None or source_video_codec == target.video_codec)
        and (target.audio_codec is None or source_audio_codec == target.audio_codec)
    )
    if source_container == target.container and codecs_match:
        return ProcessingPlan.PASSTHROUGH
    if codecs_match:
        return ProcessingPlan.REMUX
    return ProcessingPlan.TRANSCODE
