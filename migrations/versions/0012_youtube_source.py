"""Seed the YouTube source before the Generic Web fallback."""

from __future__ import annotations

from alembic import op

revision = "0012_youtube_source"
down_revision = "0011_telegram_delivery_execution"
branch_labels = None
depends_on = None

YOUTUBE_ID = "019c3000-0000-7000-8000-000000000012"


def upgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        INSERT INTO sources.sources
            (id, key, title, adapter_key, enabled, sort_order, capabilities, public_config,
             created_at, updated_at)
        VALUES
            ('019c3000-0000-7000-8000-000000000012', 'youtube', 'YouTube',
             'youtube', true, 100,
             '{"content":["video","short","playlist","live_replay","thumbnail"],"actions":["auto","video","audio","image","all","metadata_only"],"collections":true}'::jsonb,
             '{}'::jsonb, now(), now())
        ON CONFLICT (key) DO UPDATE SET
            title = EXCLUDED.title, adapter_key = EXCLUDED.adapter_key, enabled = true,
            sort_order = EXCLUDED.sort_order, capabilities = EXCLUDED.capabilities,
            updated_at = now()
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM sources.sources WHERE id = '019c3000-0000-7000-8000-000000000012'")
