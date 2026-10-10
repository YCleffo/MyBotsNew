# MyBots

This repository is a **new project**. The legacy MyBots backend is intentionally not a dependency or compatibility target.

Phase 6 and Phase 7 are frozen after the final release gate passed on 2026-10-09.

## Current core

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
- PostgreSQL integration and local transport E2E release tests;
- architecture docs, ADRs, DBML and the Codex master prompt.
- Phase 7 Telegram gateway and delivery: configurable Bot API client, `getMe` readiness,
  long polling, durable update inbox/offset, idempotent delivery intents, reconciliation,
  media-group planning and delivery through the shared durable worker.

## Telegram bot process

After applying migrations and configuring `TELEGRAM_BOT_TOKEN` plus
`TELEGRAM_BOT_API_BASE_URL`, start the combined bot process:

```powershell
python -m mybots.bot
```

This process owns Telegram polling, the durable worker, and the scheduler. Do not run
`python -m mybots` or a second bot process alongside it for the same deployment.
`python -m mybots` is worker and scheduler only, without polling. Without a Telegram
token it registers only the download handler, so it cannot claim delivery jobs. The
bot command requires a token and exits with an error if it is missing. Compose starts
the combined bot command and therefore also requires a token.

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

## Release gate

```powershell
$env:MYBOTS_TEST_DATABASE_URL = "postgresql+asyncpg://mybots_test:password@127.0.0.1:55433/mybots_test"
.\scripts\test-phase7.ps1
```

For the Phase 8 offline gate, install Node.js 22+ and run:

```powershell
.\scripts\test-phase8.ps1
```

The mandatory CI suite runs `pytest -m "not live"`. The `live` tests require
external YouTube and Telegram access and a separate disposable PostgreSQL database;
run them explicitly with `scripts/test-phase8.ps1 -Live`.

For the real YouTube gate, point to a second disposable PostgreSQL database:

```powershell
$env:MYBOTS_LIVE_TEST_DATABASE_URL = "postgresql+asyncpg://mybots_test:password@127.0.0.1:55433/mybots_live_test"
$env:MYBOTS_YOUTUBE_LIVE_TEST_URL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
.\scripts\test-phase8.ps1 -Live
```

Add `-TelegramLive` and `MYBOTS_TELEGRAM_LIVE_CHAT_ID` to send real video, audio,
thumbnail, Shorts and a playlist to that chat through the local Bot API server.
The live probe requires YouTube and Telegram access. The Docker image includes
Node.js for yt-dlp's YouTube challenge solver.

Use a disposable PostgreSQL database whose name contains `test` or `release`. The
release script runs Alembic through head, migration/schema checks, Phase 6 and 7
integration/E2E tests, Ruff, Pyright, and `git diff --check`. It requires FFmpeg and
ffprobe. The mandatory E2E suite uses local HTTP fixtures and an isolated Bot API
endpoint; optional live tests use public YouTube and Telegram. The suite does not
touch the database configured by `POSTGRES_*`.

## Important boundaries

- No Redis/RabbitMQ/Celery in the initial architecture.
- No runtime DDL.
- No global service locator/runtime namespace.
- No Telegram cloud fallback when local API is required.
- No source adapter may own Telegram delivery or FFmpeg policy.
- `mirror`, `gallery`, and `api` packages are reserved module boundaries, not current features.

## Current phase

Phase 8 adds YouTube video, Shorts, audio, thumbnail and playlist resolution through
the existing Media Core. Its release gate passed on disposable databases on
2026-10-10; see `docs/PHASE8_RELEASE.md`. Community Posts are planned for Phase 8.1.

## Windows telegram-bot-api path note

For a typical CMake/MSBuild Release build, the executable is usually located at:

```text
...\telegram-bot-api\build\Release\telegram-bot-api.exe
```

`scripts/dev.ps1` also detects this common `Release` subdirectory automatically if `.env` points one level too high at `build\telegram-bot-api.exe`.
