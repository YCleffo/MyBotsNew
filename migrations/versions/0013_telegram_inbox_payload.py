"""Keep the complete Telegram update before acknowledging its offset."""

from __future__ import annotations

from alembic import op

revision = "0013_telegram_inbox_payload"
down_revision = "0012_youtube_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE telegram.updates ADD COLUMN raw_payload jsonb")
    op.execute("UPDATE telegram.updates SET raw_payload = '{}'::jsonb WHERE raw_payload IS NULL")
    op.execute("ALTER TABLE telegram.updates ALTER COLUMN raw_payload SET NOT NULL")


def downgrade() -> None:
    op.execute("ALTER TABLE telegram.updates DROP COLUMN raw_payload")
