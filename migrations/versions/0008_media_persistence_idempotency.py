"""DB-enforced idempotency for resolved media graphs."""

from __future__ import annotations

from alembic import op

revision = "0008_media_persistence_idempotency"
down_revision = "0007_media_core_hardening"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE media.collections ADD COLUMN IF NOT EXISTS request_item_id uuid REFERENCES downloads.request_items(id) ON DELETE SET NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_media_collections_request_item ON media.collections (request_item_id) WHERE request_item_id IS NOT NULL"
    )
    op.execute("ALTER TABLE media.origins ADD COLUMN IF NOT EXISTS resolved_position integer")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_media_origins_request_position ON media.origins (request_item_id, resolved_position) WHERE request_item_id IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS media.uq_media_origins_request_position")
    op.execute("DROP INDEX IF EXISTS media.uq_media_collections_request_item")
    op.execute("ALTER TABLE media.origins DROP COLUMN IF EXISTS resolved_position")
    op.execute("ALTER TABLE media.collections DROP COLUMN IF EXISTS request_item_id")
