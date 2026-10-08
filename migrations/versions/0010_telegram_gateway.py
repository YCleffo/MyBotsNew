"""Durable polling inbox and Telegram delivery routing context.

Revision ID: 0010_telegram_gateway
Revises: 0009_phase6_release_gate
"""

from __future__ import annotations

from alembic import op

revision = "0010_telegram_gateway"
down_revision = "0009_phase6_release_gate"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS telegram")
    op.execute("""CREATE TABLE telegram.polling_state (
        bot_key varchar(128) PRIMARY KEY,
        last_update_id bigint NOT NULL DEFAULT 0,
        updated_at timestamptz NOT NULL DEFAULT now()
    )""")
    op.execute("""CREATE TABLE telegram.updates (
        update_id bigint PRIMARY KEY,
        chat_id bigint,
        message_id bigint,
        update_type varchar(32) NOT NULL,
        received_at timestamptz NOT NULL DEFAULT now(),
        processed_at timestamptz,
        status varchar(32) NOT NULL DEFAULT 'received',
        error text
    )""")
    op.execute("CREATE INDEX ix_telegram_updates_status ON telegram.updates (status, received_at)")
    op.execute("ALTER TABLE delivery.deliveries ADD COLUMN telegram_chat_id bigint")
    op.execute("ALTER TABLE delivery.deliveries ADD COLUMN reply_to_message_id bigint")
    op.execute("ALTER TABLE delivery.deliveries ADD COLUMN message_thread_id bigint")
    op.execute(
        "ALTER TABLE delivery.deliveries ADD COLUMN download_request_id uuid REFERENCES downloads.requests(id) ON DELETE SET NULL"
    )
    op.execute(
        "CREATE INDEX ix_deliveries_download_request ON delivery.deliveries (download_request_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS delivery.ix_deliveries_download_request")
    op.execute("ALTER TABLE delivery.deliveries DROP COLUMN IF EXISTS download_request_id")
    op.execute("ALTER TABLE delivery.deliveries DROP COLUMN IF EXISTS message_thread_id")
    op.execute("ALTER TABLE delivery.deliveries DROP COLUMN IF EXISTS reply_to_message_id")
    op.execute("ALTER TABLE delivery.deliveries DROP COLUMN IF EXISTS telegram_chat_id")
    op.execute("DROP TABLE IF EXISTS telegram.updates")
    op.execute("DROP TABLE IF EXISTS telegram.polling_state")
    op.execute("DROP SCHEMA IF EXISTS telegram")
