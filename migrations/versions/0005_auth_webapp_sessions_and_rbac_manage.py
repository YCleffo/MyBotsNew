"""Seed admin.roles.manage permission and add auth.webapp_sessions table.

Revision ID: 0005_auth_webapp_sessions_and_rbac_manage
Revises: 0004_downloads_reconciliation_and_origin
"""

from __future__ import annotations

from alembic import op

revision: str = "0005_auth_webapp_sessions_and_rbac_manage"
down_revision: str | None = "0004_downloads_reconciliation_and_origin"
branch_labels = None
depends_on = None

UPGRADE_STATEMENTS = [
    # 1. Additive RBAC permission seed for admin.roles.manage
    """
    INSERT INTO core.permissions (id, code, description)
    VALUES (
        gen_random_uuid(),
        'admin.roles.manage',
        'Manage and grant/revoke system and user roles'
    )
    ON CONFLICT (code) DO NOTHING
    """,
    # Dynamically bind admin.roles.manage to admin role by business codes (no fixed UUID assumptions)
    """
    INSERT INTO core.role_permissions (role_id, permission_id)
    SELECT r.id, p.id
    FROM core.roles r
    CROSS JOIN core.permissions p
    WHERE r.code = 'admin' AND p.code = 'admin.roles.manage'
    ON CONFLICT (role_id, permission_id) DO NOTHING
    """,

    # 2. Create schema auth
    "CREATE SCHEMA IF NOT EXISTS auth",

    # 3. Create table auth.webapp_sessions
    """
    CREATE TABLE IF NOT EXISTS auth.webapp_sessions (
        id uuid PRIMARY KEY,
        user_id uuid NOT NULL CONSTRAINT fk_auth_webapp_sessions_user REFERENCES core.users(id) ON DELETE CASCADE,
        token_hash char(64) NOT NULL,
        init_data_hash char(64) NOT NULL,
        csrf_token_hash char(64),
        telegram_auth_date timestamptz NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        last_seen_at timestamptz NOT NULL DEFAULT now(),
        expires_at timestamptz NOT NULL,
        revoked_at timestamptz
    )
    """,

    # 4. Indexes for auth.webapp_sessions
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_auth_webapp_sessions_token_hash ON auth.webapp_sessions (token_hash)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_auth_webapp_sessions_init_data_hash ON auth.webapp_sessions (init_data_hash)",
    "CREATE INDEX IF NOT EXISTS ix_auth_webapp_sessions_user_expires ON auth.webapp_sessions (user_id, expires_at)",
    "CREATE INDEX IF NOT EXISTS ix_auth_webapp_sessions_expires_at ON auth.webapp_sessions (expires_at)",
]

DOWNGRADE_STATEMENTS = [
    "DROP TABLE IF EXISTS auth.webapp_sessions CASCADE",
    "DROP SCHEMA IF EXISTS auth CASCADE",
    """
    DELETE FROM core.role_permissions
    WHERE permission_id IN (SELECT id FROM core.permissions WHERE code = 'admin.roles.manage')
    """,
    "DELETE FROM core.permissions WHERE code = 'admin.roles.manage'",
]


def upgrade() -> None:
    for statement in UPGRADE_STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE_STATEMENTS:
        op.execute(statement)
