# MyBots Greenfield Starter

This repository is a **new project**. The legacy MyBots backend is intentionally not a dependency or compatibility target.

## What is already prepared

- `src/mybots` package boundaries and composition root;
- typed environment configuration;
- structured logging baseline;
- SQLAlchemy 2 async + asyncpg engine lifecycle;
- Alembic async configuration;
- `0001_greenfield` migration implementing the supplied DBML;
- PostgreSQL 18 Compose service using the PostgreSQL 18+ `/var/lib/postgresql` volume layout;
- one-shot `migrate` Compose service so the application itself never performs DDL;
- Docker image with FFmpeg + ffprobe;
- optional NVIDIA GPU Compose override;
- host-native local Telegram Bot API orchestration shell;
- starter tests and CI;
- architecture docs, ADRs, DBML and the Codex master prompt.
- Phase 7 Telegram gateway and delivery: configurable Bot API client, `getMe` readiness,
  long polling, durable update inbox/offset, idempotent delivery intents, reconciliation,
  media-group planning and delivery through the shared durable worker.

## Telegram bot process

After applying migrations and configuring `TELEGRAM_BOT_TOKEN` plus
`TELEGRAM_BOT_API_BASE_URL`, run the poller separately from the durable worker:

```powershell
python -m mybots.bot
```

The bot executes `getMe` before polling. It accepts plain URLs and `/image`, `/video`,
`/audio`, `/all`, plus `/start`, `/help`, `/status`, and `/cancel`. Bot API tokens are
kept only in settings secrets and never logged.

## First start on Windows

```powershell
.\scripts\init.ps1
# Edit .env
.\scripts\dev.ps1
```

With NVIDIA GPU access:

```powershell
.\scripts\dev.ps1 -WithGpu
```

If you want this repository to start your **already existing** `telegram-bot-api.exe` in the same terminal lifecycle:

```powershell
# Configure TELEGRAM_BOT_API_EXECUTABLE, TELEGRAM_API_ID and TELEGRAM_API_HASH in .env
.\scripts\dev.ps1 -WithGpu -StartTelegramApi
```

The executable is not bundled or downloaded.

## Plain Docker commands

CPU/base mode:

```bash
docker compose up --build
```

GPU mode:

```bash
docker compose -f compose.yaml -f compose.gpu.yaml up --build
```

The startup order is:

```text
postgres healthy -> migrate exits 0 -> mybots-app starts
```

## Diagnostics

```powershell
.\scripts\check.ps1
.\scripts\check.ps1 -WithGpu
```

or:

```bash
docker compose run --rm mybots-app python -m mybots.diagnostics
```

This reports PostgreSQL readiness/revision, FFmpeg/ffprobe presence, whether FFmpeg was compiled with `h264_nvenc`, and whether `nvidia-smi` is visible. It does not yet perform the final NVENC encode self-test; that belongs to the media-core phase.

## Local Python development

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
```

Then point `POSTGRES_HOST` to a reachable PostgreSQL instance and run:

```powershell
alembic upgrade head
python -m mybots
```

## Verify

```powershell
ruff check .
ruff format --check .
pyright
pytest
```

The PostgreSQL integration test runs when `MYBOTS_TEST_DATABASE_URL` is configured.

## Important boundaries

- No Redis/RabbitMQ/Celery in the initial architecture.
- No runtime DDL.
- No global service locator/runtime namespace.
- No Telegram cloud fallback when local API is required.
- No source adapter may own Telegram delivery or FFmpeg policy.
- `mirror`, `gallery`, and `api` packages are reserved module boundaries, not current features.

## Next Codex task

Read `docs/prompts/MYBOTS_GREENFIELD_CORE_MASTER_PROMPT.md`, but note that this starter already performs most of Phase 0–2 infrastructure work. Codex should first audit and validate this starter rather than recreating it, then continue with Phase 3 only after the baseline passes lint, migrations, tests, Docker startup and DB constraint verification.

## Windows telegram-bot-api path note

For a typical CMake/MSBuild Release build, the executable is usually located at:

```text
...\telegram-bot-api\build\Release\telegram-bot-api.exe
```

`scripts/dev.ps1` also detects this common `Release` subdirectory automatically if `.env` points one level too high at `build\telegram-bot-api.exe`.
