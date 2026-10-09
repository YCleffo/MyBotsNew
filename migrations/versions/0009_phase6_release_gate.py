"""Seed the production Generic Web source used by the frozen Phase 6 pipeline.

Revision ID: 0009_phase6_release_gate
Revises: 0008_media_persistence_idempotency
"""

from __future__ import annotations

from alembic import op

revision = "0009_phase6_release_gate"
down_revision = "0008_media_persistence_idempotency"
branch_labels = None
depends_on = None

GENERIC_WEB_ID = "019c3000-0000-7000-8000-000000000009"


def upgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        INSERT INTO sources.sources
            (id, key, title, adapter_key, enabled, sort_order, capabilities, public_config,
             created_at, updated_at)
        VALUES
            ('019c3000-0000-7000-8000-000000000009', 'generic_web', 'Generic Web',
             'generic_web', true, 10000,
             '{"content":["image","video","audio","document","article","gallery"],"actions":["auto","all","image","video","audio","document","metadata_only"],"collections":true}'::jsonb,
             '{}'::jsonb, now(), now())
        ON CONFLICT (key) DO UPDATE
        SET title = EXCLUDED.title, adapter_key = EXCLUDED.adapter_key, enabled = true,
            sort_order = EXCLUDED.sort_order, capabilities = EXCLUDED.capabilities,
            updated_at = now()
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM sources.sources WHERE id = '019c3000-0000-7000-8000-000000000009'")
