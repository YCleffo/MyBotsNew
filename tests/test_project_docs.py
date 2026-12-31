"""Keep both project manuals aligned with the bot menu and HTTP API."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from mybots.modules.api.app import create_app
from mybots.telegram.channels import CHANNEL_COMMANDS
from mybots.telegram.commands import FAST_COMMANDS, LIBRARY_COMMANDS, MENU
from mybots.telegram.workspace_commands import ADMIN_COMMANDS

DOCS = Path(__file__).resolve().parents[1] / "docs"


@pytest.mark.parametrize("language", ["en", "ru"])
def test_project_manual(language: str) -> None:
    manual = (DOCS / f"PROJECT.{language}.md").read_text(encoding="utf-8")
    commands = (
        {"/" + key for key in MENU}
        | FAST_COMMANDS
        | LIBRARY_COMMANDS
        | ADMIN_COMMANDS
        | CHANNEL_COMMANDS
    )
    assert commands <= set(re.findall(r"/[a-z][a-z_0-9]*", manual))

    paths = create_app().openapi()["paths"]
    operations = {f"{verb.upper()} {path}" for path, methods in paths.items() for verb in methods}
    described = set(re.findall(r"(?:GET|POST|PUT|PATCH|DELETE) /api/[a-z0-9/{_}]+", manual))
    assert described == operations

    anchors = re.findall(r'<a id="([a-z]+)"></a>', manual)
    assert anchors and len(anchors) == len(set(anchors))
    for ref in re.findall(r"\]\(([^)]+)\)", manual):
        if ref.startswith("#"):
            assert ref[1:] in anchors
        elif not ref.startswith("https://"):
            assert (DOCS / ref.split("#")[0]).exists(), ref
