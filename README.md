# MyBots

MyBots downloads media from public links and sends the result to Telegram. The service includes a personal gallery, video notes, YouTube search and optional source-specific channels. See the [Russian command guide](docs/TELEGRAM.md) for the source catalog, examples and limits.

Справочник Telegram для телефона · [TXT](src/mybots/telegram/MyBots.txt) · [Markdown](src/mybots/telegram/MyBots.md) · команды `/guide` и `/guide_md`.

Instagram supports Reels, photo and video posts, and ordered mixed carousels. Individual video Stories require an authorized operator session. See [Source Access & Cookies](docs/SOURCE_ACCESS.md) for setup and [Testing](docs/TESTING.md) for the optional Instagram smoke.

## Quick Start

```powershell
# 1. Initialize environment and dependencies
.\scripts\init.ps1

# 2. Edit the .env created by init.ps1 and set credentials.

# 3. Build once, initialize a new database and start the bot
docker compose build mybots-app
docker compose up -d --wait postgres
docker compose --profile maintenance run --rm --no-deps migrate
docker compose up -d --no-build --wait mybots-app
```

For an all-Docker deployment, enable [the local Bot API service](docs/OPERATIONS.md#local-bot-api-in-docker) in `.env` before running Compose. For an existing database, follow the controlled migration and rollback procedure in [Operations](docs/OPERATIONS.md). To run the local bot worker directly:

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
