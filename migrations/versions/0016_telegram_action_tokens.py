"""Durable result action tokens for Telegram callback queries.

Revision ID: 0016_telegram_action_tokens
Revises: 0015_source_auth_profiles
"""

from __future__ import annotations

from alembic import op

revision = "0016_telegram_action_tokens"
down_revision = "0015_source_auth_profiles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE telegram.action_tokens (
            id uuid PRIMARY KEY,
            token varchar(64) NOT NULL,
            action_kind varchar(32) NOT NULL,
            user_id uuid REFERENCES core.users(id) ON DELETE SET NULL,
            telegram_user_id bigint NOT NULL,
            chat_id bigint NOT NULL,
            delivery_id uuid REFERENCES delivery.deliveries(id) ON DELETE CASCADE,
            request_id uuid REFERENCES downloads.requests(id) ON DELETE CASCADE,
            media_item_id uuid REFERENCES media.media_items(id) ON DELETE CASCADE,
            asset_id uuid REFERENCES media.assets(id) ON DELETE SET NULL,
            created_at timestamptz NOT NULL,
            expires_at timestamptz NOT NULL,
            CONSTRAINT uq_telegram_action_tokens_token UNIQUE (token)
        )
        """
    )
    op.execute("CREATE INDEX ix_telegram_action_tokens_token ON telegram.action_tokens (token)")
    op.execute(
        "CREATE INDEX ix_telegram_action_tokens_expires_at ON telegram.action_tokens (expires_at)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE telegram.action_tokens CASCADE;")
