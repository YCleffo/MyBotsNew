# Operations & Deployment Guide

This guide covers setup, Docker containerization, database migrations, cookie mounting, backup routines, and production troubleshooting.

---

## 1. Local Environment Setup

### Prerequisites
- Python 3.12 for the supported runtime and CI. On Windows, the release gate runs PostgreSQL integration tests and benchmarks in the Linux Docker image.
- PostgreSQL 18
- FFmpeg and ffprobe binaries on `PATH`
- Node.js (for yt-dlp JS challenge support)

### Initialization
```powershell
# Run setup script
.\scripts\init.ps1

# Configure environment variables
Copy-Item .env.example .env
# Edit .env with your credentials (POSTGRES_PASSWORD, TELEGRAM_BOT_TOKEN)

# Run database migrations
.\.venv\Scripts\alembic.exe upgrade head

# Start local worker and bot
python -m mybots.bot
```

---

## 2. Docker & Compose Deployment

Production deployment utilizes `compose.yaml`:

```powershell
# Start PostgreSQL and an application matched to its schema
docker compose up -d --wait postgres
docker compose up -d mybots-app

# View real-time logs
docker compose logs -f mybots-app
```

### Cookie Directory Mount
Operator cookie files are mounted read-only into the application container:
- Host Path: `./runtime/cookies`
- Container Path: `/run/mybots/cookies` (read-only: `:ro`)
- Environment Setting: `SOURCE_AUTH_COOKIE_ROOT=/run/mybots/cookies`

If the directory does not exist on the host, the application starts normally and operates in anonymous mode.
Add or atomically replace Netscape cookie files under a source-key subdirectory, for example `runtime/cookies/youtube/account.txt`. The registry rescans on its configured interval and tracks file metadata revisions in PostgreSQL. Never put cookie contents in `.env` or a job payload.

---

## 3. Database Migrations

MyBots separates application code from schema modifications. The application **never executes DDL at runtime**.

```powershell
# Check current database migration status
alembic current

# Apply pending migrations in the explicitly enabled maintenance service
docker compose --profile maintenance run --rm --no-deps migrate
```

The Compose maintenance profile requires explicit activation. The runtime exits when the schema revision differs from its expected revision. SIGTERM stops polling and lets the worker drain within the 180-second Compose grace period. Jobs running past the worker grace period are recovered through leases.

### Controlled 0019 release

1. Record the running image ID, revision and worker status. Build a candidate image and record its immutable ID or registry digest. Rehearse migration and runtime startup on a disposable restore using that image.
2. In the approved window, stop `mybots-app` and wait for job drain. Capture a PostgreSQL custom-format backup and matching media snapshot. Verify the backup with `pg_restore --list` and an isolated restore. Record the original application image and backup together.
3. Use a Compose override that sets both `migrate.image` and `mybots-app.image` to the verified candidate. Run the one-shot maintenance service with `--no-deps`. Read `alembic current` before starting the candidate with `up -d --no-build mybots-app`.
4. Check `docker compose ps`, diagnostic output, polling, queue depth, old leases and ambiguous sends. Test a controlled public download only with an approved Telegram test account. Monitor for 30 minutes after rollout.
5. For a schema-incompatible rollback, stop the candidate. Restore the matched backup to a separate database and launch the old image against that revision after verification. Preserve the failed rollout database for review and account for writes made after the backup. Migration 0019 is forward-only because new deliveries and user records may already depend on its schema and Instagram row.

Telegram album acknowledgements are committed for the entire batch. When the remote result is unknown after an attempted send, delivery records `telegram_send_ambiguous` for operator reconciliation. Check the destination before any manual resend. The database enforces one poller per bot token for instances sharing that PostgreSQL database.

---

## 4. Backup & Disaster Recovery

### PostgreSQL Database Backup
```bash
# Create timestamped SQL dump
pg_dump -U mybots_app -d mybots -F c -b -v -f /backup/mybots_$(date +%Y%m%d_%H%M%S).dump

# Restore from backup
pg_restore -U mybots_app -d mybots -v /backup/mybots_20261010_120000.dump
```

### Media Storage & Secret Material
- Backup the persistent media directory: `MEDIA_ROOT` (default `/data/media` or `./data/media`).
- Maintain an encrypted offsite copy of operator cookie files: `./runtime/cookies/`.

---

## 5. Diagnostics & Health Monitoring

The application outputs structured JSON logs. Current diagnostic events include `runtime_ready`, `job_worker_started`, `job_succeeded`, `job_retryable_error`, and `callback_answer_failed`. They carry opaque IDs and status fields; profile selection is also visible through persisted `sources.auth_profiles` health metadata.

Sensitive values are handled by the structured log redactor. Operators should still avoid passing secret material in custom log fields or exception text.
