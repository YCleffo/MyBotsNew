"""Pure parsing of the limited Phase 7 command grammar."""

from __future__ import annotations

from dataclasses import dataclass

from mybots.downloads.models import DownloadAction


@dataclass(frozen=True, slots=True)
class ParsedCommand:
    name: str
    argument: str
    action: DownloadAction | None = None


_ACTIONS = {
    "/image": DownloadAction.IMAGE,
    "/video": DownloadAction.VIDEO,
    "/audio": DownloadAction.AUDIO,
    "/all": DownloadAction.ALL,
}


def parse_command(text: str) -> ParsedCommand | None:
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None
    name, _, argument = stripped.partition(" ")
    name = name.split("@", 1)[0].lower()
    if name in _ACTIONS:
        return ParsedCommand(name, argument.strip(), _ACTIONS[name])
    if name in {"/start", "/help", "/status", "/cancel"}:
        return ParsedCommand(name, argument.strip())
    return ParsedCommand(name, argument.strip())
