# MyBots

Production-grade Telegram media service designed for long-term scalability and independent source adapters. Users submit media URLs via Telegram; the engine detects the source platform, attempts anonymous retrieval first, automatically falls back to managed cookie pools when authenticated access is required, acquires media in maximum available quality, stores artifacts durably, and delivers rich result cards with interactive actions.

Instagram supports Reels, photo and video posts, and ordered mixed carousels. Individual video Stories require an authorized operator session. See [Source Access & Cookies](docs/SOURCE_ACCESS.md) for setup and [Testing](docs/TESTING.md) for the optional Instagram smoke.

## Quick Start

```powershell
# 1. Initialize environment and dependencies
.\scripts\init.ps1

# 2. Configure environment (.env)
Copy-Item .env.example .env

# 3. Initialize a new database and start the bot
docker compose up -d --wait postgres
docker compose --profile maintenance run --rm --build migrate
docker compose up -d --build mybots-app
```

For an existing database, follow the controlled migration and rollback procedure in [Operations](docs/OPERATIONS.md). To run the local bot worker directly:

```powershell
python -m mybots.bot
```

## Documentation

Comprehensive canonical documentation is organized in `docs/`:

| Document | Purpose |
| :--- | :--- |
| [Architecture](docs/ARCHITECTURE.md) | Component boundaries, durable pipelines, and dependency directions |
| [Source Access & Cookies](docs/SOURCE_ACCESS.md) | Cookie pools, anonymous-first policy, health states, rotation & security |
| [Operations](docs/OPERATIONS.md) | Deployment, migrations, backups, Docker cookie mounts, and restarts |
| [Testing](docs/TESTING.md) | Consolidated release gate, test tiers (offline/integration/live), and CI |
| [Security](docs/SECURITY.md) | Secret boundaries, credential redaction, SSRF prevention, and isolation |
| [Roadmap](docs/ROADMAP.md) | Architecture evolution, source adapters, API, and WebApp frontend |
| [ADR Index](docs/adr/README.md) | Architecture Decision Records for core infrastructure decisions |
| [Database Schema](docs/db/README.md) | Database model specification and migration guidelines |
| [WebApp Auth](docs/WEBAPP_AUTH.md) | Telegram Mini App authentication & session security |

## Development

All changes must satisfy the consolidated release gate before deployment:

```powershell
.\scripts\test.ps1
```

The gate enforces unit, integration, and E2E suites, database migration rehearsals (fresh -> HEAD, previous -> HEAD), strict static typing with Pyright, Ruff formatting/linting, and secret hygiene checks.
