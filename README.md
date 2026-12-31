# MyBots

[Документация на русском](docs/PROJECT.ru.md) · [English documentation](docs/PROJECT.en.md)

MyBots delivers media from links to Telegram private chats and, when enabled, to a user's own channels. Choose a Telegram-only installation with temporary media or enable the persistent library and optional Vue Mini App. PostgreSQL stores the queue and request history.

## Гиды для Telegram

В личном чате `/guide` выдаёт один TXT по роли, `/guide_md` — Markdown. Для пересылки клиенту запроси `/guide user` или `/guide_md user`. Для медиатеки в полном режиме есть `/guide library`.

| Гид | TXT | Markdown |
| --- | --- | --- |
| Пользователь | [TXT](src/mybots/telegram/MyBots.txt) | [MD](src/mybots/telegram/MyBots.md) |
| Администратор | [TXT](src/mybots/telegram/MyBots-Admin.txt) | [MD](src/mybots/telegram/MyBots-Admin.md) |
| Владелец | [TXT](src/mybots/telegram/MyBots-Owner.txt) | [MD](src/mybots/telegram/MyBots-Owner.md) |
| Медиатека | [TXT](src/mybots/telegram/MyBots-Library.txt) | [MD](src/mybots/telegram/MyBots-Library.md) |

## Quick Start

For a new Telegram-only VPS, follow [the Compose setup](docs/PROJECT.en.md#install). The commands below use the files selected by your local `.env`.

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
