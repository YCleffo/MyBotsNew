"""Add asset_role column to media.assets.

Revision ID: 0017_asset_role
Revises: 0016_telegram_action_tokens
"""

from __future__ import annotations

from alembic import op

revision = "0017_asset_role"
down_revision = "0016_telegram_action_tokens"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE media.assets ADD COLUMN asset_role varchar(32)")
    # Backfill: asset_role mirrors the existing kind column semantics
    op.execute("UPDATE media.assets SET asset_role = kind")
    op.execute("ALTER TABLE media.assets ALTER COLUMN asset_role SET NOT NULL")
    op.execute("ALTER TABLE media.assets ALTER COLUMN asset_role SET DEFAULT 'original'")


def downgrade() -> None:
    op.execute("ALTER TABLE media.assets DROP COLUMN asset_role")
