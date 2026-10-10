"""Durable source auth profile health and cooldown tracking.

Revision ID: 0015_source_auth_profiles
Revises: 0014_asset_media_kind
"""

from __future__ import annotations

from alembic import op

revision = "0015_source_auth_profiles"
down_revision = "0014_asset_media_kind"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE sources.auth_profiles (
            id uuid PRIMARY KEY,
            source_key varchar(64) NOT NULL,
            profile_key varchar(64) NOT NULL,
            state varchar(32) NOT NULL DEFAULT 'unknown',
            consecutive_failures integer NOT NULL DEFAULT 0,
            last_success_at timestamptz,
            last_failure_at timestamptz,
            last_failure_code varchar(64),
            cooldown_until timestamptz,
            last_seen_at timestamptz,
            created_at timestamptz NOT NULL,
            updated_at timestamptz NOT NULL,
            CONSTRAINT uq_source_auth_profiles_source_profile UNIQUE (source_key, profile_key)
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_source_auth_profiles_source_key ON sources.auth_profiles (source_key)"
    )
    op.execute(
        "CREATE INDEX ix_source_auth_profiles_cooldown_until ON sources.auth_profiles (cooldown_until)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE sources.auth_profiles CASCADE;")
