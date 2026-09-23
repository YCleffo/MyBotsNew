"""Add lease_token column to jobs.jobs for robust worker lease safety.

Revision ID: 0003_jobs_lease_token
Revises: 0002_core_rbac_seed
"""

from __future__ import annotations

from alembic import op

revision: str = "0003_jobs_lease_token"
down_revision: str | None = "0002_core_rbac_seed"
branch_labels = None
depends_on = None

UPGRADE_STATEMENTS = [
    "ALTER TABLE jobs.jobs ADD COLUMN IF NOT EXISTS lease_token varchar(128)",
    "CREATE INDEX IF NOT EXISTS ix_jobs_lease_token ON jobs.jobs (lease_token)",
]

DOWNGRADE_STATEMENTS = [
    "DROP INDEX IF EXISTS jobs.ix_jobs_lease_token",
    "ALTER TABLE jobs.jobs DROP COLUMN IF EXISTS lease_token",
]


def upgrade() -> None:
    for statement in UPGRADE_STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE_STATEMENTS:
        op.execute(statement)
