from __future__ import annotations

import re
from pathlib import Path

from mybots.db.health import EXPECTED_ALEMBIC_REVISION


def test_runtime_revision_matches_the_sole_alembic_head() -> None:
    revisions: dict[str, str | None] = {}
    for migration in Path("migrations/versions").glob("[0-9]*.py"):
        text = migration.read_text(encoding="utf-8")
        revision = re.search(r'^revision\s*(?::[^=]+)?=\s*"([^"]+)"', text, re.MULTILINE)
        parent = re.search(r'^down_revision\s*(?::[^=]+)?=\s*"([^"]+)"', text, re.MULTILINE)
        assert revision is not None, migration
        revisions[revision.group(1)] = parent.group(1) if parent else None
    parents = {parent for parent in revisions.values() if parent is not None}
    heads = set(revisions) - parents
    assert heads == {EXPECTED_ALEMBIC_REVISION}


def test_media_pipeline_seed_declares_generic_web_source() -> None:
    migration = Path("migrations/versions/0009_phase6_release_gate.py").read_text(encoding="utf-8")
    assert "generic_web" in migration
    assert "019c3000-0000-7000-8000-000000000009" in migration
