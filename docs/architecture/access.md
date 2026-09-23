# Access & RBAC Architecture

## Overview

The MyBots access control architecture provides centralized, deterministic role-based access control (RBAC).

All access control logic is isolated inside `mybots.access.service.AccessService`. No Telegram handlers or infrastructure components perform scattered `if user.id == ...` checks or arbitrary role string comparisons.

## Core Invariants

1. **Separation of Domain User and Telegram Identity**:
   - `core.users` represents the system identity, status (`active`, `blocked`, `deleted`), locale, and timezone.
   - `core.telegram_identities` holds Telegram-specific profile information (`telegram_user_id`, `username`, `first_name`, etc.).
   - A single domain user owns a Telegram identity. The unique index on `telegram_user_id` provides final race protection when provisioning users concurrently.

2. **Access Context**:
   - `AccessContext` is an immutable, request-scoped snapshot containing `user_id`, `is_active` flag, `roles` (frozenset of role codes), and `permissions` (frozenset of permission codes).
   - Blocked or deleted users immediately fail authentication with `UserBlockedError`.

3. **System Roles and Permissions**:
   - Seeded deterministically via Alembic migration `0002_core_rbac_seed` with stable UUID constants.
   - Roles:
     - `user`: Standard role for provisioned users (`downloads.create`, `downloads.cancel_own`, `sources.use`).
     - `admin`: System administration role (`admin.access` + all user permissions).
   - No personal Telegram IDs or administrator credentials are ever hardcoded in migrations or source code.
