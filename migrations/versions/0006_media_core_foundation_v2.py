"""Add first-class media collections, origins and extended actions."""

from __future__ import annotations

from alembic import op

revision = "0006_media_core_foundation_v2"
down_revision = "0005_auth_webapp_sessions_and_rbac_manage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TYPE downloads.download_action ADD VALUE IF NOT EXISTS 'all'")
    op.execute("ALTER TYPE downloads.download_action ADD VALUE IF NOT EXISTS 'image'")
    op.execute(
        """CREATE TABLE IF NOT EXISTS media.collections (
            id uuid PRIMARY KEY,
            source_id uuid REFERENCES sources.sources(id) ON DELETE SET NULL,
            external_id varchar(255), kind varchar(32) NOT NULL,
            canonical_url text, title text, description text,
            author_name varchar(255), metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )"""
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_media_collections_source ON media.collections (source_id)"
    )
    op.execute(
        """CREATE TABLE IF NOT EXISTS media.collection_items (
            collection_id uuid NOT NULL REFERENCES media.collections(id) ON DELETE CASCADE,
            media_item_id uuid NOT NULL REFERENCES media.media_items(id) ON DELETE CASCADE,
            position integer NOT NULL CHECK (position > 0),
            role varchar(32), metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
            PRIMARY KEY (collection_id, media_item_id),
            UNIQUE (collection_id, position)
        )"""
    )
    op.execute(
        """CREATE TABLE IF NOT EXISTS media.origins (
            id uuid PRIMARY KEY,
            media_item_id uuid NOT NULL REFERENCES media.media_items(id) ON DELETE CASCADE,
            origin_kind varchar(32) NOT NULL CHECK (origin_kind IN ('url', 'telegram_file', 'user_upload', 'generated')),
            origin_ref text, metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now()
        )"""
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_media_origins_item ON media.origins (media_item_id)")
    op.execute(
        """CREATE TABLE IF NOT EXISTS delivery.delivery_items (
            delivery_id uuid NOT NULL REFERENCES delivery.deliveries(id) ON DELETE CASCADE,
            asset_id uuid NOT NULL REFERENCES media.assets(id) ON DELETE RESTRICT,
            position integer NOT NULL CHECK (position > 0),
            caption text, metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
            PRIMARY KEY (delivery_id, asset_id),
            UNIQUE (delivery_id, position)
        )"""
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS delivery.delivery_items")
    op.execute("DROP TABLE IF EXISTS media.origins")
    op.execute("DROP TABLE IF EXISTS media.collection_items")
    op.execute("DROP TABLE IF EXISTS media.collections")
