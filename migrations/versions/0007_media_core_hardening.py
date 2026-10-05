"""Consolidate legacy URL origins into the canonical media.origins table."""

from __future__ import annotations

from alembic import op

revision = "0007_media_core_hardening"
down_revision = "0006_media_core_foundation_v2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for statement in [
        "ALTER TABLE media.origins ADD COLUMN IF NOT EXISTS request_item_id uuid REFERENCES downloads.request_items(id) ON DELETE SET NULL",
        "ALTER TABLE media.origins ADD COLUMN IF NOT EXISTS source_id uuid REFERENCES sources.sources(id) ON DELETE SET NULL",
        "ALTER TABLE media.origins ADD COLUMN IF NOT EXISTS normalized_ref text",
        "ALTER TABLE media.origins ADD COLUMN IF NOT EXISTS origin_hash char(64)",
        "ALTER TABLE media.origins ADD COLUMN IF NOT EXISTS observed_at timestamptz NOT NULL DEFAULT now()",
        "ALTER TABLE media.origins ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now()",
        "INSERT INTO media.origins (id, media_item_id, request_item_id, source_id, origin_kind, origin_ref, normalized_ref, origin_hash, observed_at, created_at) SELECT id, media_item_id, request_item_id, source_id, 'url', original_url, normalized_url, url_hash, observed_at, observed_at FROM media.media_origins ON CONFLICT (id) DO NOTHING",
        "DROP TABLE IF EXISTS media.media_origins",
        "CREATE INDEX IF NOT EXISTS ix_media_origins_request_item ON media.origins (request_item_id)",
        "CREATE INDEX IF NOT EXISTS ix_media_origins_hash ON media.origins (origin_hash)",
    ]:
        op.execute(statement)


def downgrade() -> None:
    raise RuntimeError("0007 is intentionally not reversible without restoring legacy origin rows")
