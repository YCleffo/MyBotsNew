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

# Edit the .env created by init.ps1 (POSTGRES_PASSWORD, TELEGRAM_BOT_TOKEN).

# Run database migrations
.\.venv\Scripts\alembic.exe upgrade head

# Start local worker and bot
python -m mybots.bot
```

---

## 2. Docker & Compose Deployment

### Telegram-only production

For a server without the Mini App, include `compose.telegram-only.yaml` last. It sets
`APP_TELEGRAM_ONLY=true` and builds the `bot` stage without the frontend. Omit the
Mini App, tunnel and GPU overlays on a CPU-only VPS. Set these values in the server's
`.env` alongside the existing database, bot and local Telegram API settings.

```dotenv
APP_ENV=production
COMPOSE_FILE=compose.yaml:compose.telegram.yaml:compose.telegram-only.yaml
MYBOTS_IMAGE=mybots:telegram-only
JOBS_CPU_CONCURRENCY=1
JOBS_NETWORK_CONCURRENCY=2
JOBS_PER_USER_CONCURRENCY=1
DOWNLOADS_MAX_ITEMS_PER_REQUEST=10
```

Use a semicolon between Compose files on Windows. The concurrency settings above
are a starting point for a 4 GB server. Follow the normal first startup and
migration steps below. The bot does not require a public web origin or link secret.
Run `docker compose exec -T mybots-app python -m mybots.diagnostics` and check
`telegram_only=true`, `webapp_enabled=false` and `status=RUNNING`.

When switching an existing installation, drain active uploads and jobs first.
Stop its Mini App tunnel using the old Compose configuration. Change the Compose
files and image tag, then rebuild and recreate only the app.

```sh
docker compose build mybots-app
docker compose up -d --no-deps --no-build --wait mybots-app
```

The app accepts private messages, retains channel bindings and copies confirmed
messages within Telegram. It skips gallery indexing, audio imports and bookmarks.
New files live under `MEDIA_TEMP_ROOT/telegram-only` during processing and retries.
Confirmed sends release them immediately. Scheduler maintenance retries cleanup
every 30 seconds, including terminal failures and cancellations. Later audio and
video-note actions can fetch the sent video again using its Telegram file ID.
PostgreSQL still holds job and message metadata. The local Telegram Bot API manages
its own data volume. Monitor free space for that volume and for temporary downloads.

To restore the full app, drain the queue, remove the Telegram-only overlay, ensure
`APP_TELEGRAM_ONLY=false`, restore the Mini App configuration and build the full
image. Start the configured services again. Existing library files are untouched.
Telegram-only downloads are never imported retroactively.

### Standard deployment

Use `compose.yaml` with an existing database at the matching revision. For a new volume, follow the [first startup sequence](../README.md#quick-start). Use a unique database password and set `APP_ENV=production`. Build the application once with `docker compose build mybots-app`. Both the migration service and the bot use `MYBOTS_IMAGE`. Only the bot receives the bot token.

```powershell
# Start PostgreSQL and an application matched to its schema
docker compose up -d --wait postgres
docker compose up -d --no-build --wait mybots-app
docker compose exec -T mybots-app python -m mybots.diagnostics

# View real-time logs
docker compose logs -f mybots-app
```

### Local Bot API in Docker

The base file supports a host-native Bot API. To run all three services together on Windows, set these values in the local `.env` before starting Compose.

```dotenv
COMPOSE_FILE=compose.yaml;compose.telegram.yaml
TELEGRAM_BOT_API_AUTOSTART=false
```

Use `:` as the file separator on Linux and macOS. Configure `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` for the API service and `TELEGRAM_BOT_TOKEN` for the application. The override routes the application to `http://telegram-bot-api:8081` inside the Compose network. The API port is unpublished. Its state lives on `telegram_bot_api_data`. Protect that volume as sensitive data. Keep the host executable stopped when using this configuration.

On Windows hosts with NVIDIA support in Docker, append `;compose.gpu.yaml` to `COMPOSE_FILE` to expose the GPU to the application. Keep `MEDIA_PREFERRED_VIDEO_BACKEND=auto` for CPU fallback. Remove the GPU override if Docker cannot allocate a GPU at startup.

See [GPU encoding and the optional home PC](GPU.md) for the single-host setup,
the VPS connection, owner controls and rollback.

Use `docker compose config --services` to confirm which services are selected. The unfiltered configuration contains secrets. Inspect health with `docker compose ps` and run diagnostics inside the running application so it can read the polling heartbeat. Allow at least one long poll for readiness. An API health check alone only confirms a local listener.

The poller syncs the private command menu on startup and retains extra operator commands. The default and language-specific scopes remain unchanged. Check the bot identity and menu with `.\scripts\sync-telegram-menu.ps1`. If the startup sync failed, run the script with `-Apply` to retry and verify the result.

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
# Read only. The Alembic environment initializes the version table even for "current".
'SELECT version_num FROM public.alembic_version;' | docker compose exec -T postgres sh -c 'psql -XAt -v ON_ERROR_STOP=1 -U $POSTGRES_USER -d $POSTGRES_DB'

# Apply pending migrations in the explicitly enabled maintenance service
docker compose --profile maintenance run --rm --no-deps migrate
```

The Compose maintenance profile requires explicit activation. The runtime exits when the schema revision differs from its expected revision. SIGTERM stops polling and lets the worker drain within the 180-second Compose grace period. Jobs running past the worker grace period are recovered through leases.

### Controlled release and rollback

The current schema is [`0021_miniapp`](../migrations/versions/0021_miniapp.py). See the [current deployment guide](PROJECT.en.md#upgrade) before upgrading. The earlier `0020_public_sources` migration registers 14 public sources and enforces one Telegram channel per owner and source. It leaves existing source settings in place. This migration is forward-only. Keep the 0019 database backup together with its application image.

For local video notes the application reads the Bot API data volume through a read-only mount at the same absolute path. Group 101 is specific to the pinned image. Check the group and directory access again after changing the Bot API image. File paths returned by getFile can contain credentials and must stay out of logs.

1. Record the running image ID, revision and worker status. Build a candidate image and record its immutable ID or registry digest. Rehearse migration and runtime startup on a disposable restore using that image.
2. In the approved window, stop `mybots-app` and wait for job drain. Capture a PostgreSQL custom-format backup and matching media snapshot. Verify the backup with `pg_restore --list` and an isolated restore. Record the original application image and backup together.
3. Set `MYBOTS_IMAGE` to the verified local image. Run the one-shot maintenance service with `--no-deps`. Check the revision using the read-only query above before starting the application with `up -d --no-build mybots-app`.
4. Check `docker compose ps`, diagnostic output, polling, queue depth, old leases and ambiguous sends. Confirm live delivery only with an authorized chat and content. Monitor after rollout.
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

## Журналы бота

В Docker Compose рядом с диагностикой JSON выводятся читаемые записи с метками `[commands]`, `[downloads]` и `[errors]`. Откройте терминал в каталоге проекта.

```powershell
docker compose logs --tail 100 -f mybots-app
docker compose logs --tail 100 -f mybots-app | Select-String '\[(downloads|commands|errors)\]'
Get-Content -Encoding UTF8 -Wait -Tail 30 .\data\logs\downloads.log
```

### Цветной просмотр в PowerShell

Запускайте из корня MyBots. Для выхода нажмите Ctrl+C. Команда показывает только события бота из последних 200 строк Docker и продолжает следить за новыми. Параметр `-Color` включает цвет даже при заданной переменной `NO_COLOR`. Профиль PowerShell менять не нужно.

```powershell
.\scripts\logs.ps1 -Color
.\scripts\logs.ps1 -Kind errors -Tail 1000 -Color
.\scripts\logs.ps1 -Path .\data\logs\downloads.log -Once -Color
.\scripts\logs.ps1 -Kind downloads -Once -NoColor
```

Голубой выделяет ссылку и площадку, зелёный — успешную отправку, красный — ошибку, жёлтый — пользователя и метку источника. Команды выделены пурпурным. Нажмите на ссылку, если терминал позволяет её открыть, или скопируйте адрес целиком. Пометка «Источник (сайт)» ведёт на главную страницу, когда точный адрес публикации нельзя вывести без риска раскрыть личные данные. Сами файлы журналов и стандартный вывод Docker остаются текстовыми.

`-Kind` принимает `all`, `commands`, `downloads` и `errors`. Для просмотра архива укажите его путь после `-Path`. При чтении файла после ротации откройте новый файл ещё раз или используйте просмотр через Docker.

| Файл в `./data/logs/` | События                                                                 |
| --------------------- | ----------------------------------------------------------------------- |
| `commands.log`        | Принятые команды без аргументов, включая запросы отчётов                |
| `downloads.log`       | Входящие ссылки, результат выдачи, кружки, аудио и копирование в каналы |
| `errors.log`          | Ошибки загрузок, выдачи и завершившихся с ошибкой задач                 |

Время в UTC. Каждая строка содержит Telegram ID и доступное имя пользователя, источник, действие и результат. При выдаче файла добавляется количество и известный размер. Для поддерживаемых публичных публикаций сохраняется адрес без параметров доступа, для остальных ссылок только домен. Промежуточные попытки и технические сбои ищите в диагностике Docker. Отдельная команда `/log` управляет уровнем диагностики.

Перед первым запуском на Windows создайте каталог командой `New-Item -ItemType Directory -Force .\data\logs` или запустите `.\scripts\init.ps1`. На Linux при установке с нуля можно выполнить `sudo install -d -m 0700 -o 10001 -g 10001 ./data/logs` из каталога проекта. Приложение работает с UID 10001.

Compose использует `APP_JOURNAL_DIR=/data/logs` внутри тома `./data`. При запуске без Docker для записи на диск задайте `APP_JOURNAL_DIR` самостоятельно. Дайте процессу приложения права на запись в каталог и ограничьте доступ к нему и выводу Docker. При первом событии после полуночи UTC прежний файл получает суффикс даты. По умолчанию хранится до 14 архивов каждой категории плюс текущий файл. Число архивов задаёт `APP_JOURNAL_BACKUPS` от 1 до 365. Настройка не меняет сроки хранения PostgreSQL и журнала Docker. Если путь недоступен, проверьте `journal_file_unavailable` в консоли.

[Команды владельца и выгрузка отчётов](TELEGRAM.md#отчёты-владельца) используют сохранённую историю базы, в том числе после очистки временных медиа.

## Очереди Telegram

Разбор ссылок и получение файлов используют разные обработчики в PostgreSQL. Задания `download` разбирают публикации, `asset_acquisition` получают файлы. Обе стадии читают уже существующие задания из `default`. Для коротких команд и их текстовых ответов выделена очередь `commands`. Её лимит на пользователя независим от текущей передачи файла. Поиск трека обслуживает один обработчик очереди `songs`. Кэш хранит до 128 текстовых результатов в памяти процесса.

- `JOBS_RESOLVE_CONCURRENCY` задаёт число одновременных разборов, по умолчанию 2.
- `JOBS_NETWORK_CONCURRENCY` ограничивает параллельные получения файлов, по умолчанию 4. Для небольшого VPS начните с 2.
- `JOBS_COMMAND_CONCURRENCY` по умолчанию 2 для обработки команд и 2 для их ответов.
- `JOBS_ADAPTIVE_CONCURRENCY=true` включает проверку каждые две секунды при выдаче работы. В Linux учитываются квоты CPU и рабочая память cgroup v2. При отсутствии лимитов используются нагрузка хоста и доступная память.
- При загрузке CPU от 92% или памяти от 80% приём новых задач разбора, скачивания, обычного ввода, CPU и GPU ограничивается половиной слотов с округлением вверх. При памяти от 90% остаётся один слот на обработчик. Запущенные задачи продолжаются. Полный лимит возвращается после трёх замеров ниже 78% CPU и 73% памяти. Переходы записываются как `worker_pressure`.
- `/queue` показывает порядковый номер активной заявки по времени приёма. Заявки, отложенные на время обслуживания, исключаются. Место не предсказывает время готовности, поскольку объём файлов, лимиты источников и повторные попытки различаются.

После обновления дождитесь готовности всех обработчиков в `python -m mybots.diagnostics`. Для повторной выдачи документации проверьте `/guide` и `/guide_md`. Пакет mybots.telegram содержит [четыре гида](TELEGRAM.md) в двух форматах. Проверьте также клиентскую версию через `/guide user`.
