"""Reconcile download requests schema, add transport-neutral origin idempotency and DB check constraints.

Revision ID: 0004_downloads_reconciliation_and_origin
Revises: 0003_jobs_lease_token
"""

from __future__ import annotations

from alembic import op

revision: str = "0004_downloads_reconciliation_and_origin"
down_revision: str | None = "0003_jobs_lease_token"
branch_labels = None
depends_on = None

UPGRADE_STATEMENTS = [
    # 1. Add missing/reconciled columns to downloads.requests
    "ALTER TABLE downloads.requests ADD COLUMN IF NOT EXISTS telegram_message_id bigint",
    "ALTER TABLE downloads.requests ADD COLUMN IF NOT EXISTS cancelled_item_count integer NOT NULL DEFAULT 0",
    "ALTER TABLE downloads.requests ADD COLUMN IF NOT EXISTS origin_kind varchar(32)",
    "ALTER TABLE downloads.requests ADD COLUMN IF NOT EXISTS origin_request_key varchar(160)",

    # 2. Add transport-neutral unique partial index on origin key
    (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_download_requests_origin_key "
        "ON downloads.requests (origin_kind, origin_request_key) "
        "WHERE origin_request_key IS NOT NULL"
    ),

    # 3. High-value DB CHECK constraints
    # downloads.requests
    "ALTER TABLE downloads.requests ADD CONSTRAINT chk_download_requests_item_count CHECK (item_count >= 0)",
    "ALTER TABLE downloads.requests ADD CONSTRAINT chk_download_requests_completed_count CHECK (completed_item_count >= 0)",
    "ALTER TABLE downloads.requests ADD CONSTRAINT chk_download_requests_failed_count CHECK (failed_item_count >= 0)",
    "ALTER TABLE downloads.requests ADD CONSTRAINT chk_download_requests_cancelled_count CHECK (cancelled_item_count >= 0)",
    "ALTER TABLE downloads.requests ADD CONSTRAINT chk_download_requests_completed_le_total CHECK (completed_item_count <= item_count)",
    "ALTER TABLE downloads.requests ADD CONSTRAINT chk_download_requests_failed_le_total CHECK (failed_item_count <= item_count)",
    "ALTER TABLE downloads.requests ADD CONSTRAINT chk_download_requests_cancelled_le_total CHECK (cancelled_item_count <= item_count)",

    # downloads.request_items
    "ALTER TABLE downloads.request_items ADD CONSTRAINT chk_download_request_items_position CHECK (position > 0)",

    # jobs.jobs
    "ALTER TABLE jobs.jobs ADD CONSTRAINT chk_jobs_attempt_count CHECK (attempt_count >= 0)",
    "ALTER TABLE jobs.jobs ADD CONSTRAINT chk_jobs_max_attempts CHECK (max_attempts >= 1)",
    "ALTER TABLE jobs.jobs ADD CONSTRAINT chk_jobs_timeout_seconds CHECK (timeout_seconds IS NULL OR timeout_seconds > 0)",
    "ALTER TABLE jobs.jobs ADD CONSTRAINT chk_jobs_payload_version CHECK (payload_version >= 1)",
]

DOWNGRADE_STATEMENTS = [
    # Drop CHECK constraints
    "ALTER TABLE jobs.jobs DROP CONSTRAINT IF EXISTS chk_jobs_payload_version",
    "ALTER TABLE jobs.jobs DROP CONSTRAINT IF EXISTS chk_jobs_timeout_seconds",
    "ALTER TABLE jobs.jobs DROP CONSTRAINT IF EXISTS chk_jobs_max_attempts",
    "ALTER TABLE jobs.jobs DROP CONSTRAINT IF EXISTS chk_jobs_attempt_count",
    "ALTER TABLE downloads.request_items DROP CONSTRAINT IF EXISTS chk_download_request_items_position",
    "ALTER TABLE downloads.requests DROP CONSTRAINT IF EXISTS chk_download_requests_cancelled_le_total",
    "ALTER TABLE downloads.requests DROP CONSTRAINT IF EXISTS chk_download_requests_failed_le_total",
    "ALTER TABLE downloads.requests DROP CONSTRAINT IF EXISTS chk_download_requests_completed_le_total",
    "ALTER TABLE downloads.requests DROP CONSTRAINT IF EXISTS chk_download_requests_cancelled_count",
    "ALTER TABLE downloads.requests DROP CONSTRAINT IF EXISTS chk_download_requests_failed_count",
    "ALTER TABLE downloads.requests DROP CONSTRAINT IF EXISTS chk_download_requests_completed_count",
    "ALTER TABLE downloads.requests DROP CONSTRAINT IF EXISTS chk_download_requests_item_count",

    # Drop index
    "DROP INDEX IF EXISTS downloads.uq_download_requests_origin_key",

    # Drop columns
    "ALTER TABLE downloads.requests DROP COLUMN IF EXISTS origin_request_key",
    "ALTER TABLE downloads.requests DROP COLUMN IF EXISTS origin_kind",
    "ALTER TABLE downloads.requests DROP COLUMN IF EXISTS cancelled_item_count",
    "ALTER TABLE downloads.requests DROP COLUMN IF EXISTS telegram_message_id",
]


def upgrade() -> None:
    for statement in UPGRADE_STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE_STATEMENTS:
        op.execute(statement)
