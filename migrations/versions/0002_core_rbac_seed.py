"""Seed minimal system RBAC roles and permissions.

Revision ID: 0002_core_rbac_seed
Revises: 0001_greenfield
"""

from __future__ import annotations

from alembic import op

revision: str = "0002_core_rbac_seed"
down_revision: str | None = "0001_greenfield"
branch_labels = None
depends_on = None

ROLE_USER_ID = "018f0000-0000-7000-8000-000000000001"
ROLE_ADMIN_ID = "018f0000-0000-7000-8000-000000000002"

PERM_DOWNLOADS_CREATE_ID = "018f0000-0000-7000-8000-000000000011"
PERM_DOWNLOADS_CANCEL_OWN_ID = "018f0000-0000-7000-8000-000000000012"
PERM_SOURCES_USE_ID = "018f0000-0000-7000-8000-000000000013"
PERM_ADMIN_ACCESS_ID = "018f0000-0000-7000-8000-000000000014"

UPGRADE_STATEMENTS = [
    # Seed roles
    f"""
    INSERT INTO core.roles (id, code, title, description, is_system)
    VALUES
        ('{ROLE_USER_ID}', 'user', 'Standard User', 'Default role for provisioned users', true),
        ('{ROLE_ADMIN_ID}', 'admin', 'Administrator', 'Full system administration role', true)
    ON CONFLICT (code) DO NOTHING
    """,
    # Seed permissions
    f"""
    INSERT INTO core.permissions (id, code, description)
    VALUES
        ('{PERM_DOWNLOADS_CREATE_ID}', 'downloads.create', 'Create download requests'),
        ('{PERM_DOWNLOADS_CANCEL_OWN_ID}', 'downloads.cancel_own', 'Cancel own download requests'),
        ('{PERM_SOURCES_USE_ID}', 'sources.use', 'Use registered media sources'),
        ('{PERM_ADMIN_ACCESS_ID}', 'admin.access', 'Access administrative features and endpoints')
    ON CONFLICT (code) DO NOTHING
    """,
    # Seed role_permissions
    f"""
    INSERT INTO core.role_permissions (role_id, permission_id)
    VALUES
        ('{ROLE_USER_ID}', '{PERM_DOWNLOADS_CREATE_ID}'),
        ('{ROLE_USER_ID}', '{PERM_DOWNLOADS_CANCEL_OWN_ID}'),
        ('{ROLE_USER_ID}', '{PERM_SOURCES_USE_ID}'),
        ('{ROLE_ADMIN_ID}', '{PERM_DOWNLOADS_CREATE_ID}'),
        ('{ROLE_ADMIN_ID}', '{PERM_DOWNLOADS_CANCEL_OWN_ID}'),
        ('{ROLE_ADMIN_ID}', '{PERM_SOURCES_USE_ID}'),
        ('{ROLE_ADMIN_ID}', '{PERM_ADMIN_ACCESS_ID}')
    ON CONFLICT (role_id, permission_id) DO NOTHING
    """,
]

DOWNGRADE_STATEMENTS = [
    f"""
    DELETE FROM core.role_permissions
    WHERE role_id IN ('{ROLE_USER_ID}', '{ROLE_ADMIN_ID}')
    """,
    f"""
    DELETE FROM core.permissions
    WHERE id IN (
        '{PERM_DOWNLOADS_CREATE_ID}',
        '{PERM_DOWNLOADS_CANCEL_OWN_ID}',
        '{PERM_SOURCES_USE_ID}',
        '{PERM_ADMIN_ACCESS_ID}'
    )
    """,
    f"""
    DELETE FROM core.roles
    WHERE id IN ('{ROLE_USER_ID}', '{ROLE_ADMIN_ID}')
    """,
]


def upgrade() -> None:
    for statement in UPGRADE_STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE_STATEMENTS:
        op.execute(statement)
