# Database Architecture & Schema Artifacts

This directory contains database documentation and schema specification artifacts for MyBots.

## Artifacts

- **`mybots_core_phase1_greenfield.dbml`**: Authoritative DBML design artifact capturing the initial PostgreSQL relational model across domains (`core`, `sources`, `media`, `downloads`, `delivery`, `jobs`, `telegram`).
- **Alembic Migrations (`migrations/versions/`)**: The executable evolutionary source of truth for all schema revisions from revision `0001` up to current HEAD (`0016_telegram_action_tokens`).

## Guidelines

- All persistent schema evolution must proceed via sequential forward migrations in `migrations/versions/`.
- No runtime DDL (`CREATE TABLE`, `ALTER TABLE`) is permitted outside migration scripts.
- Secrets (tokens, cookies, private keys) are strictly forbidden from database storage.
