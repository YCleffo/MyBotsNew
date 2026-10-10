"""Persist media semantics independently of source-specific variant keys."""

from __future__ import annotations

from alembic import op

revision = "0014_asset_media_kind"
down_revision = "0013_telegram_inbox_payload"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE media.assets ADD COLUMN media_kind varchar(16)")
    op.execute(
        """
        UPDATE media.assets AS asset
        SET media_kind = CASE
            WHEN asset.kind = 'audio' THEN 'audio'
            WHEN asset.kind IN ('thumbnail', 'cover') THEN 'image'
            WHEN asset.kind = 'video_note' THEN 'video'
            ELSE item.kind::text
        END
        FROM media.media_items AS item
        WHERE item.id = asset.media_item_id
        """
    )
    op.execute("ALTER TABLE media.assets ALTER COLUMN media_kind SET NOT NULL")
    op.execute(
        "ALTER TABLE media.assets ADD CONSTRAINT ck_media_assets_media_kind "
        "CHECK (media_kind IN ('video', 'audio', 'image', 'animation', 'document', 'unknown'))"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE media.assets DROP CONSTRAINT ck_media_assets_media_kind")
    op.execute("ALTER TABLE media.assets DROP COLUMN media_kind")
