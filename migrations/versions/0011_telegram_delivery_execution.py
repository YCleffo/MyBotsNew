"""Collection-capable delivery intents and durable item send state."""

from __future__ import annotations

from alembic import op

revision = "0011_telegram_delivery_execution"
down_revision = "0010_telegram_gateway"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE delivery.deliveries ALTER COLUMN media_item_id DROP NOT NULL")
    op.execute("ALTER TABLE delivery.deliveries ALTER COLUMN kind DROP NOT NULL")
    for statement in (
        "ADD COLUMN status varchar(32) NOT NULL DEFAULT 'pending'",
        "ADD COLUMN telegram_message_id bigint",
        "ADD COLUMN telegram_file_id text",
        "ADD COLUMN telegram_file_unique_id text",
        "ADD COLUMN response_metadata jsonb NOT NULL DEFAULT '{}'::jsonb",
        "ADD COLUMN last_error_code varchar(128)",
        "ADD COLUMN last_error_message text",
        "ADD COLUMN sent_at timestamptz",
        "ADD COLUMN updated_at timestamptz NOT NULL DEFAULT now()",
    ):
        op.execute(f"ALTER TABLE delivery.delivery_items {statement}")
    op.execute(
        "CREATE INDEX ix_delivery_items_status ON delivery.delivery_items (status, updated_at)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS delivery.ix_delivery_items_status")
    for column in (
        "updated_at",
        "sent_at",
        "last_error_message",
        "last_error_code",
        "response_metadata",
        "telegram_file_unique_id",
        "telegram_file_id",
        "telegram_message_id",
        "status",
    ):
        op.execute(f"ALTER TABLE delivery.delivery_items DROP COLUMN IF EXISTS {column}")
    op.execute("ALTER TABLE delivery.deliveries ALTER COLUMN kind SET NOT NULL")
    op.execute("ALTER TABLE delivery.deliveries ALTER COLUMN media_item_id SET NOT NULL")
