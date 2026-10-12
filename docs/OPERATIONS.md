# Operations & Deployment Guide

This guide covers setup, Docker containerization, database migrations, cookie mounting, backup routines, and production troubleshooting.

---

## 1. Local Environment Setup

### Prerequisites
- Python 3.12 for the supported runtime and CI; the Windows release gate can run its test suite in the Python 3.12 Docker image when the host uses another version.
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
# Start PostgreSQL, run one-shot migrations, and start the bot service
docker compose up -d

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

# Apply pending migrations to HEAD
alembic upgrade head

# Roll back a revision (if necessary)
alembic downgrade -1
```

In Docker Compose, the `migrate` service runs once on startup and must complete before `mybots-app` launches.
The app service has a 180-second stop grace period so SIGTERM can stop claims, wait for active jobs, and close database connections. Jobs still running after their worker grace period are recovered through leases.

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
