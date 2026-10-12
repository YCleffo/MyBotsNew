"""Source access hardening and distributed profile leasing.

Revision ID: 0018_source_access_hardening
Revises: 0017_asset_role
"""

from __future__ import annotations

from alembic import op

revision = "0018_source_access_hardening"
down_revision = "0017_asset_role"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Sources auth profiles hardening: material revision and distributed lease columns
    op.execute("ALTER TABLE sources.auth_profiles ADD COLUMN material_revision varchar(64)")
    op.execute("ALTER TABLE sources.auth_profiles ADD COLUMN lease_owner varchar(128)")
    op.execute("ALTER TABLE sources.auth_profiles ADD COLUMN lease_token uuid")
    op.execute("ALTER TABLE sources.auth_profiles ADD COLUMN lease_until timestamptz")
    op.execute(
        "CREATE INDEX ix_source_auth_profiles_lease ON sources.auth_profiles (source_key, lease_until)"
    )

    op.execute(
        """
        CREATE TABLE delivery.telegram_file_cache (
            asset_id uuid PRIMARY KEY REFERENCES media.assets(id) ON DELETE CASCADE,
            file_id text NOT NULL,
            updated_at timestamptz NOT NULL
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE delivery.telegram_file_cache")
    op.execute("DROP INDEX IF EXISTS sources.ix_source_auth_profiles_lease")
    op.execute("ALTER TABLE sources.auth_profiles DROP COLUMN lease_until")
    op.execute("ALTER TABLE sources.auth_profiles DROP COLUMN lease_token")
    op.execute("ALTER TABLE sources.auth_profiles DROP COLUMN lease_owner")
    op.execute("ALTER TABLE sources.auth_profiles DROP COLUMN material_revision")
