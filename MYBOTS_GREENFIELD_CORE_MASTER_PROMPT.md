# MYBOTS GREENFIELD — CORE MASTER PROMPT FOR CODEX

## 0. Status of this project

This is a **brand-new project**.

The previous MyBots backend is **out of scope** and must not be treated as a migration target, compatibility target, reference architecture, or source of implementation patterns.

Do not:
- import old modules;
- copy old runtime/container patterns;
- preserve old database schemas;
- create compatibility wrappers;
- recreate a global `runtime.py`;
- recreate several unrelated in-memory queue implementations;
- port legacy database helpers;
- design around legacy file paths;
- design around old `.venv`;
- use old code unless the user explicitly supplies a small isolated behavior/specification to reproduce.

Build the new system from first principles.

The authoritative database design for this phase is:

`mybots_core_phase1_greenfield.dbml`

If this file is present, read it before changing any persistence code.

---

# 1. Product

MyBots is a Telegram media bot.

A user sends one or more media URLs.

The application must be able to:
1. identify a source adapter;
2. normalize and validate the URL;
3. create a durable request and request items;
4. schedule durable jobs;
5. download media;
6. inspect media using ffprobe;
7. decide whether the media can be sent unchanged;
8. remux it when only the container needs changing;
9. transcode it when actual codec/pixel-format conversion is required;
10. create Telegram-specific variants such as video notes;
11. send the result through a **separate local Telegram Bot API server**;
12. persist durable state for restart/recovery.

Later modules will add:
- YouTube;
- Instagram;
- other source adapters;
- Mirror;
- Gallery;
- HTTP API / Web UI.

Those later modules must be able to attach without rewriting the core.

---

# 2. Non-negotiable architecture

Target dependency direction:

```text
Telegram handlers
        |
        v
Application services
        |
        +-------------------+
        |                   |
        v                   v
   Downloads            Delivery
        |                   |
        v                   v
   Source adapters     Telegram gateway
        |
        v
   Media pipeline
        |
        v
     Jobs engine
        |
        v
   Repositories
        |
        v
    PostgreSQL
```

Infrastructure implements application/domain ports.

Domain/application code must not import:
- aiogram objects;
- SQLAlchemy session globals;
- Docker-specific details;
- subprocess globals;
- module-level mutable service locators.

No global application namespace.

No `getattr(runtime, ...)`.

No dynamic rebinding of function globals.

No hidden import-order dependency.

Dependencies are created in `bootstrap.py` and injected explicitly.

---

# 3. Target runtime topology

The target local/development topology is:

```text
Windows host
│
├── existing telegram-bot-api.exe
│   └── separate process
│       └── local mode
│
├── Docker Desktop + WSL2
│
└── docker compose
    ├── mybots-app
    │   ├── Telegram polling
    │   ├── application services
    │   ├── durable job scheduler/workers
    │   ├── source adapters
    │   ├── media pipeline
    │   ├── ffmpeg
    │   ├── ffprobe
    │   └── NVIDIA NVENC access
    │
    └── postgres
```

Important:

`telegram-bot-api` is **not part of the MyBots application container**.

The executable already exists on the host.

Do not download it.

Do not build it.

Do not vendor it.

Do not put it inside the Python image.

The MyBots application talks to it over HTTP using a configurable base URL.

For Docker Desktop on Windows the development URL may resolve through `host.docker.internal`, but this must be configuration, never a hardcoded application constant.

The Telegram API server has its own lifecycle and own configuration.

The MyBots application must not require `TELEGRAM_API_ID` or `TELEGRAM_API_HASH`; those belong to the standalone Telegram Bot API process.

MyBots needs only the bot-facing configuration needed to talk to that server.

---

# 4. Local Telegram Bot API requirements

Create a dedicated adapter:

```text
TelegramGateway
```

The rest of the application must not know whether Telegram requests go to:
- the official cloud endpoint;
- a local Telegram Bot API server;
- a test fake.

For the production/development target in this project, use the separate local Bot API server.

Required settings:

```text
TELEGRAM_BOT_TOKEN
TELEGRAM_BOT_API_BASE_URL
TELEGRAM_BOT_API_LOCAL_MODE=true
TELEGRAM_POLL_TIMEOUT_SECONDS
TELEGRAM_REQUEST_TIMEOUT_SECONDS
```

Never log `TELEGRAM_BOT_TOKEN`.

At startup:

1. validate configuration;
2. check that the configured Telegram Bot API endpoint is reachable;
3. perform a bounded authentication/readiness check;
4. fail clearly if the required local server is unavailable;
5. do not silently switch to `api.telegram.org`.

## First-time switch from Telegram cloud Bot API

The first migration of an already-running bot from Telegram's cloud Bot API to the local Bot API server is an explicit setup operation.

Document a manual/setup command for calling Telegram `logOut` against the cloud Bot API before the bot is launched locally.

Do not call `logOut` on every application startup.

Do not hide this state transition inside normal bootstrap logic.

Do not build application correctness around the Telegram server sharing the application's filesystem.

## Phase 1 upload rule

The application container and host-native Telegram Bot API process do **not** share filesystem path semantics.

Therefore, in Phase 1:

**upload generated media through HTTP multipart to the local Telegram Bot API server.**

Do not pass:

```text
/app/media/file.mp4
```

to a Windows-host Telegram API process and assume that it can open it.

Later, an optional shared-filesystem optimization may be implemented only through an explicit path mapping contract, for example:

```text
APP_MEDIA_ROOT=/data/media
TELEGRAM_API_MEDIA_ROOT=D:\MyBots\media
```

but that optimization is NOT part of the first implementation.

The abstraction must make adding it later possible.

---

# 5. One console, separate processes

The user wants as few manually managed consoles as possible.

Maintain process separation but allow one developer entry point.

Eventually provide:

```text
scripts/dev.ps1
```

that can:

1. validate the configured existing `telegram-bot-api.exe`;
2. start it as an external child process if requested;
3. run `docker compose up`;
4. stream/label logs in the same terminal where practical;
5. propagate Ctrl+C;
6. shut down child processes cleanly;
7. fail fast if a required process cannot start.

This script is orchestration only.

It must not make `telegram-bot-api` part of the Python application lifecycle or application architecture.

The executable path must be configurable:

```text
TELEGRAM_BOT_API_EXECUTABLE
```

Never hardcode a developer-specific Windows path in Python source.

---

# 6. Docker-first requirement

The application is Docker-first.

Create:

```text
Dockerfile
compose.yaml
.dockerignore
```

Compose initially contains:

```text
mybots-app
postgres
```

Do not add Redis.

Do not add RabbitMQ.

Do not add Kafka.

Do not add Celery.

PostgreSQL is the durable queue backend in Phase 1.

The app image must contain:
- Python runtime;
- ffmpeg;
- ffprobe;
- all required runtime libraries.

The app container must be able to receive NVIDIA GPU access when Docker Desktop/WSL2 exposes it.

Do not merely assume NVENC exists.

Provide an explicit verification path.

The application must remain functional when GPU encoding is unavailable.

---

# 7. FFmpeg / FFprobe / GPU architecture

Media processing is a first-class core subsystem.

Target package:

```text
src/mybots/media/
    models.py
    probe.py
    compatibility.py
    profiles.py

    processing/
        service.py
        runner.py
        backends.py
        remux.py
        transcode.py
        video_note.py
        thumbnail.py
        audio.py
```

Required abstractions:

```text
MediaProbe
MediaCompatibilityService
MediaProcessingService
FfmpegRunner
EncodingBackend
MediaProfile
```

`FfmpegRunner`:
- uses async subprocess APIs;
- never invokes shell command strings;
- passes argument arrays;
- supports cancellation;
- supports timeouts;
- kills child processes cleanly;
- captures bounded stderr;
- emits structured errors;
- never blocks the event loop.

At application startup determine available encoding capabilities.

Preferred order:

```text
NVENC -> CPU fallback
```

Support at minimum:

```text
h264_nvenc
libx264
```

Do not rely only on the presence of the encoder name.

Provide a lightweight capability/self-test command so deployment can prove that the selected encoder actually works.

GPU availability is a capability, not a requirement for application startup unless configuration explicitly marks it mandatory.

---

# 8. Media compatibility strategy

Never transcode every video automatically.

Every downloaded media file goes through:

```text
DOWNLOAD
   ↓
FFPROBE
   ↓
MEDIA PLAN
   ├── PASSTHROUGH
   ├── REMUX
   └── TRANSCODE
```

Definitions:

### PASSTHROUGH
The existing file is already compatible with the delivery target.

Do not invoke ffmpeg unnecessarily.

### REMUX
Codecs are suitable but the container/layout needs conversion.

Use stream copy when possible.

No quality loss.

### TRANSCODE
Codec, pixel format, geometry or Telegram-specific requirements require actual conversion.

Use NVENC when available and allowed by the profile.

Fallback to CPU.

Initial universal/Telegram-safe video target:

```text
container: MP4
video codec: H.264
pixel format: yuv420p
audio codec: AAC when audio exists
faststart: enabled
```

Do not hardcode this logic in source adapters.

Profiles own delivery compatibility.

---

# 9. Telegram video notes

Video-note generation is a separate media transformation.

Create a profile and transformation dedicated to:

```text
telegram_video_note
```

It must be able to:
- inspect the input;
- enforce Telegram-compatible duration/geometry constraints;
- crop/scale to a square;
- encode an appropriate MP4/H.264 output;
- preserve audio when appropriate;
- generate deterministic variant keys;
- schedule work through the same durable jobs engine;
- deliver through `TelegramGateway.send_video_note`.

Do not duplicate ffmpeg command construction in Telegram handlers.

Telegram handlers request a transformation.

The media processing subsystem performs it.

---

# 10. PostgreSQL

Use PostgreSQL 18+.

Use:
- SQLAlchemy 2.x async;
- asyncpg;
- Alembic.

No synchronous database driver in async application paths.

No global connection.

No connection created during module import.

No SQL schema creation at application startup.

No `CREATE TABLE` or `ALTER TABLE` from repositories.

All schema changes go through Alembic migrations.

Use explicit transaction boundaries.

At startup the application may verify schema compatibility, but production startup must not silently mutate schema.

---

# 11. Database source of truth

Implement the supplied DBML as the baseline.

Schemas:

```text
core
sources
downloads
media
jobs
delivery

future:
mirror
gallery
```

Phase 1 implementation must not create `mirror` and `gallery` application features yet.

Their DBML exists to reserve clean module boundaries.

Core rules:

- UUID primary keys.
- Prefer UUIDv7 generated application-side.
- Telegram IDs are BIGINT.
- timestamps are TIMESTAMPTZ.
- JSONB is used only for genuinely extensible metadata/payloads.
- stable business fields remain typed columns.
- all FK and UNIQUE constraints from DBML are real database constraints.
- index names and uniqueness must exactly match migrations.
- secrets are not stored in database configuration tables.

---

# 12. Users and access

Initial core:

```text
core.users
core.telegram_identities
core.telegram_chats
core.roles
core.permissions
core.role_permissions
core.user_roles
core.user_settings
```

On first Telegram interaction:

1. resolve Telegram identity;
2. create the domain user if missing;
3. update non-sensitive Telegram profile fields;
4. enforce active/blocked status;
5. create/use access context;
6. proceed to application command handling.

Authorization must be a service/dependency, not scattered checks inside every handler.

Seed only minimal system permissions and roles through migrations.

Do not create an elaborate policy engine until needed.

---

# 13. Source registry

Source adapters are code.

Database registry stores:
- key;
- title;
- enabled state;
- adapter key;
- public capabilities;
- non-secret public configuration.

Never load executable Python names arbitrarily from database rows.

At bootstrap:

1. construct the known adapter registry in code;
2. load enabled source rows;
3. validate DB adapter keys against registered implementations;
4. expose a `SourceRegistry` service.

Target adapter contract:

```python
class SourceAdapter(Protocol):
    key: str

    def match(self, url: str) -> bool: ...
    async def normalize(self, url: str) -> NormalizedSource: ...
    async def probe(self, context: SourceContext) -> SourceMetadata: ...
    async def download(self, context: DownloadContext) -> DownloadResult: ...
```

Source adapters must not:
- receive aiogram `Message`;
- send Telegram messages;
- write queue state directly;
- depend on global database sessions;
- call delivery services;
- construct Telegram keyboards;
- own ffmpeg command policy;
- access global runtime objects.

---

# 14. Downloads model

One Telegram/user input creates:

```text
downloads.requests
```

Each URL/action creates:

```text
downloads.request_items
```

One request may contain several items.

Each item has its own:
- source;
- normalized URL;
- action;
- status;
- error;
- job chain.

Persist Telegram `update_id` for idempotency.

A duplicate/replayed update must not create duplicate work.

Do not make an aiogram update object the durable unit of work.

---

# 15. Durable jobs engine

There is exactly one durable job engine.

No separate custom download/remux/mirror queues.

The durable model is:

```text
jobs.jobs
jobs.job_dependencies
jobs.job_attempts
```

Job types can include:

```text
download
probe_media
remux
transcode
create_video_note
send_telegram
cleanup
```

Later modules may add their own types without creating a separate queue framework.

Use PostgreSQL transactional claiming.

Conceptually:

```sql
SELECT ...
FROM jobs.jobs
WHERE status IN (...)
  AND available_at <= now()
  AND lease is available
ORDER BY priority, created_at
FOR UPDATE SKIP LOCKED
LIMIT ...
```

Implement the exact query safely and test concurrency.

Required semantics:

### Durable retries

Never implement durable retry as:

```python
asyncio.create_task(asyncio.sleep(...))
```

Persist:

```text
available_at
attempt_count
last_error
```

Use exponential backoff with bounded jitter.

### Leases

A claimed job has:
- `lease_owner`;
- `lease_until`;
- heartbeat;
- an attempt row.

When a worker dies, the lease eventually expires and work can be reclaimed.

### At-least-once execution

Assume a job may run more than once after crash/recovery.

Therefore handlers must be idempotent.

Use business idempotency keys and unique constraints.

### Cancellation

Cancellation is durable:
- set `cancel_requested_at`;
- worker observes it;
- subprocess is terminated when appropriate;
- job finishes as cancelled;
- state remains inspectable after restart.

### Fairness

Do not create one forever-running asyncio task per user.

Implement fairness centrally.

At minimum:
- configurable total worker concurrency;
- configurable per-user active-job limit;
- deterministic priority + age ordering;
- no one user can occupy all worker slots indefinitely.

Design claim/scheduling code so the fairness policy can be replaced without changing job persistence.

---

# 16. Direct HTTP source adapter — first vertical slice

The first source adapter is:

```text
direct_http
```

It exists to validate the entire architecture before YouTube/Instagram complexity is introduced.

Flow:

```text
Telegram URL
→ Request
→ RequestItem
→ SourceRegistry
→ direct_http adapter
→ download job
→ media item
→ media asset
→ ffprobe
→ compatibility plan
→ optional remux/transcode
→ delivery job
→ local Telegram Bot API
→ Telegram message
```

Security is mandatory.

Direct HTTP fetching must defend against SSRF.

At minimum:
- allow only HTTP/HTTPS;
- reject unsupported URL schemes;
- reject embedded credentials;
- resolve hostnames safely;
- reject loopback;
- reject link-local;
- reject private/internal ranges unless explicitly configured;
- revalidate redirect targets;
- set connect/read/total timeouts;
- stream response;
- enforce maximum file size;
- enforce redirect count;
- bound response headers;
- generate safe filenames;
- never trust Content-Disposition paths;
- create isolated temporary workspaces.

Do not download the whole response into RAM.

---

# 17. Media storage

Phase 1 may use filesystem-backed media storage.

Create a storage abstraction:

```text
MediaStorage
```

Persist only a relative `storage_key` in PostgreSQL.

Never persist environment-specific absolute paths.

Example:

```text
storage_key:
media/2026/09/<uuid>/original.mp4
```

The actual root is configuration:

```text
MEDIA_ROOT=/data
```

The same domain model must later allow another storage backend without rewriting downloads/jobs/delivery.

Temporary files and durable assets must be separate concepts.

Cleanup must never delete a file still referenced by a successful durable asset.

---

# 18. Application bootstrap

Target:

```text
src/mybots/
    __main__.py
    bootstrap.py
    config.py

    core/
    access/
    bot/
    sources/
    downloads/
    jobs/
    media/
    delivery/
    db/
    storage/
    observability/

    modules/
        mirror/
        gallery/
        api/
```

`bootstrap.py` is the composition root.

It:
1. loads typed settings once;
2. configures logging;
3. creates DB engine/pool;
4. creates repositories;
5. creates storage;
6. creates SourceRegistry;
7. creates MediaProbe/Processing services;
8. creates TelegramGateway;
9. creates job handlers/registry;
10. creates scheduler/worker runtime;
11. creates bot dispatcher;
12. starts runtime components;
13. shuts them down in reverse order.

Application services receive dependencies explicitly.

Do not make every module import `bootstrap`.

---

# 19. Configuration

Use one typed settings model.

Recommended categories:

```text
AppSettings
PostgresSettings
TelegramSettings
MediaSettings
JobsSettings
LoggingSettings
```

Read environment at bootstrap.

Do not scatter `os.getenv()` through business code.

Provide:

```text
.env.example
```

with no real secrets.

Do not commit:

```text
.env
cookies
session data
tokens
generated media
temporary files
logs containing sensitive data
```

Configuration validation must fail with clear messages.

---

# 20. Logging and observability

Use structured logging.

Every request/job should be traceable through:

```text
correlation_id
request_id
request_item_id
job_id
attempt_id
user_id
source_key
```

Never log:
- bot token;
- API hash;
- authorization headers;
- cookies;
- session secrets;
- complete signed URLs;
- arbitrary user-provided file contents.

At startup log capabilities, for example:

```text
postgres: ready
telegram_api: ready
ffmpeg: version
ffprobe: ready
gpu: available/unavailable
h264_nvenc: available/unavailable
selected_video_backend: nvenc/libx264
```

Do not expose secrets while doing so.

---

# 21. Error model

Create typed domain/application errors.

At minimum distinguish:

```text
ValidationError
AccessDeniedError
SourceNotSupportedError
SourceFetchError
MediaProbeError
MediaProcessingError
StorageError
TelegramDeliveryError
RetryableJobError
PermanentJobError
CancelledJobError
```

Do not let raw subprocess/database/http exceptions leak into Telegram responses.

Store short machine-readable `error_code` separately from bounded human-readable diagnostic messages.

---

# 22. pyproject.toml

Create a real `pyproject.toml`.

Do not recreate a 200-package global `requirements.txt`.

Separate groups/extras:

```text
runtime
dev
test
```

Keep Phase 1 runtime minimal.

Expected runtime categories:
- aiogram;
- SQLAlchemy async;
- asyncpg;
- Alembic;
- pydantic / pydantic-settings;
- httpx;
- structured logging library if chosen.

FFmpeg is an OS/container dependency, not a Python package dependency.

Add:
- Ruff;
- Pyright or strict equivalent;
- pytest;
- pytest-asyncio;
- testcontainers or another deliberate integration-test strategy if needed.

Pin/lock dependencies reproducibly.

---

# 23. Tests

Testing is part of each phase.

Minimum test layers:

## Unit
- URL normalization;
- access checks;
- source selection;
- media compatibility planner;
- retry calculations;
- job state transitions;
- path safety.

## Database integration
Against real PostgreSQL:
- migrations from empty DB;
- FK constraints;
- UNIQUE constraints;
- job claim concurrency;
- lease expiration;
- retry scheduling;
- idempotency;
- duplicate Telegram update handling.

## Media integration
Use tiny generated fixtures:
- already-compatible MP4 -> passthrough;
- H.264 in wrong container -> remux;
- incompatible codec -> transcode;
- non-square video -> video-note transform;
- NVENC unavailable -> CPU fallback.

Do not commit large copyrighted media fixtures.

## Telegram
Use a fake/mock gateway for normal tests.

A real local Telegram Bot API smoke test must be opt-in.

---

# 24. CI

Initial CI must run:

```text
ruff check
ruff format --check
type checking
pytest unit
pytest integration
alembic upgrade head on empty PostgreSQL
application import smoke
```

Docker/deployment verification additionally needs explicit smoke commands for:

```text
ffmpeg -version
ffprobe -version
ffmpeg encoder capability
GPU visibility when GPU profile is enabled
```

Do not make ordinary unit CI require NVIDIA hardware.

---

# 25. DEVELOPMENT ORDER

Do not implement this project as one giant change.

Use atomic phases.

Each phase must end with:
- code;
- tests;
- migration when needed;
- updated docs;
- concise report;
- clean rollback point.

## PHASE 0 — Freeze architecture and DBML

Goal:
- accept the DBML as baseline;
- document architecture decisions;
- create ADRs;
- define package boundaries;
- define process topology;
- define environment names.

Create at minimum:

```text
docs/architecture/overview.md
docs/architecture/process-topology.md
docs/architecture/media-pipeline.md
docs/architecture/jobs.md
docs/db/mybots_core_phase1.dbml
docs/adr/0001-postgresql.md
docs/adr/0002-single-durable-job-engine.md
docs/adr/0003-external-local-telegram-bot-api.md
docs/adr/0004-docker-gpu-ffmpeg.md
```

No business implementation yet.

Acceptance:
- DBML is internally consistent;
- all FKs resolve;
- indexes/uniques are explicit;
- Telegram Bot API is documented as separate external process;
- file-sharing limitation is documented;
- no legacy dependencies exist.

## PHASE 1 — Project skeleton + pyproject

Create:

```text
src/mybots/
tests/
pyproject.toml
Dockerfile
compose.yaml
.env.example
.gitignore
.dockerignore
README.md
```

Create typed settings and logging shell.

No download implementation.

Acceptance:
- clean install;
- import smoke;
- container builds;
- configuration validates;
- no real secrets;
- PostgreSQL container becomes healthy.

## PHASE 2 — Bootstrap + async DB + migrations

Implement:
- SQLAlchemy async engine;
- session factory;
- repositories infrastructure;
- Alembic;
- initial migration from DBML;
- health checks;
- graceful startup/shutdown.

Acceptance:
- empty DB -> `alembic upgrade head` succeeds;
- second run is idempotent;
- application startup performs zero DDL;
- all DB constraints are verified by tests.

## PHASE 3 — Users + access + source registry

Implement:
- users;
- Telegram identities/chats;
- RBAC minimum;
- user preferences;
- source registry;
- bootstrap seeds via migration.

Acceptance:
- Telegram identity provisioning is idempotent;
- blocked users are denied centrally;
- permissions are tested;
- source registry cannot execute arbitrary DB-provided Python names.

## PHASE 4 — downloads.requests + request_items

Implement:
- request creation;
- URL extraction contract;
- per-item state;
- duplicate Telegram update protection;
- request aggregate status calculation.

Acceptance:
- duplicate update does not create duplicate request;
- multiple URLs create stable ordered request items;
- cancellation state is persisted.

## PHASE 5 — One durable jobs engine

Implement:
- jobs;
- attempts;
- dependencies;
- claim with `FOR UPDATE SKIP LOCKED`;
- lease;
- heartbeat;
- retry;
- cancellation;
- fairness/per-user limits;
- graceful worker shutdown.

Acceptance:
- crash/reclaim integration test;
- duplicate execution safety test;
- concurrent claim test;
- delayed retry survives process restart;
- no `asyncio.sleep` is the durable retry source of truth.

## PHASE 6 — direct_http vertical slice + media core

Implement:
- Direct HTTP adapter;
- SSRF protection;
- streaming downloader;
- storage;
- media item/asset creation;
- ffprobe;
- compatibility planner;
- passthrough/remux/transcode;
- FFmpeg async runner;
- NVENC detection;
- CPU fallback;
- video-note transformation.

Acceptance:
- compatible video is not transcoded;
- remux preserves streams;
- incompatible media converts;
- video-note fixture works;
- process cancellation kills ffmpeg;
- GPU absence does not break the app.

## PHASE 7 — Telegram delivery

Implement:
- `TelegramGateway`;
- custom local Bot API base URL;
- polling through local server;
- multipart file upload;
- video/audio/document/video_note delivery;
- idempotent delivery record;
- delivery job;
- bounded retries;
- startup readiness check.

Acceptance:
- app never silently falls back to Telegram cloud;
- container paths are never passed to host Telegram server as local file paths;
- fake gateway integration tests pass;
- optional real local-server smoke test can send a tiny file.

At the completion of this phase there must be a complete vertical slice:

```text
Telegram URL
→ PostgreSQL request
→ durable job
→ direct HTTP download
→ ffprobe
→ media plan
→ optional ffmpeg
→ Telegram local Bot API
→ user
```

## PHASE 8 — YouTube

Only after the vertical slice is stable.

Implement as one `SourceAdapter`.

It must reuse:
- jobs;
- media processing;
- storage;
- delivery;
- errors;
- progress/state infrastructure.

No YouTube-specific queue.

No YouTube-specific ffmpeg framework.

## PHASE 9 — Instagram

Same rule.

Do not duplicate infrastructure.

## PHASE 10 — remaining source adapters

Add one adapter at a time with contract tests.

Potential adapters are added only as required.

## PHASE 11 — Mirror module

Implement under:

```text
src/mybots/modules/mirror/
```

It consumes core services/jobs/media/delivery through public interfaces.

It does not create a second queue framework.

## PHASE 12 — Gallery module

Implement under:

```text
src/mybots/modules/gallery/
```

It references canonical `media.media_items` / assets.

It does not duplicate downloaded media metadata.

## PHASE 13 — HTTP API / server

Only now add the server module.

Goal topology remains one Python application process where safe:

```text
Telegram polling
HTTP API
scheduler/workers
```

running on the same asyncio loop.

Blocking work must already be isolated before this phase.

Do not introduce another backend process merely because the HTTP API exists.

A future process split must be possible through the durable jobs/database boundaries, but is not required for Phase 1.

---

# 26. App process and performance rule

The initial application can run:

```text
Telegram polling
scheduler
workers
```

inside one Python process.

Later the HTTP API joins the same process.

This is allowed only because:
- DB access is async;
- HTTP access is async;
- ffmpeg runs as subprocess;
- blocking work is explicitly offloaded;
- jobs are durable;
- worker concurrency is bounded.

CPU/GPU-heavy work must never execute synchronously on the asyncio event loop.

The durable queue design must allow workers to be moved to another process later without changing business semantics.

---

# 27. No premature services

Phase 1 intentionally has no:

```text
Redis
RabbitMQ
Kafka
Celery
Elasticsearch
Kubernetes
microservices
```

Do not add them "for scalability".

Introduce infrastructure only when an observed requirement cannot be reasonably met with:
- PostgreSQL;
- one asyncio application;
- bounded worker pools;
- ffmpeg subprocesses;
- NVIDIA GPU;
- the separate local Telegram Bot API server.

---

# 28. Definition of clean architecture for this project

A feature is not complete merely because it works.

It must also satisfy:

1. No hidden global dependency.
2. No duplicate queue implementation.
3. No runtime DDL.
4. No blocking I/O on event loop.
5. No source adapter talking directly to Telegram.
6. No Telegram handler calling ffmpeg directly.
7. No raw secrets in DB/logs/repository.
8. No container-specific path persisted in domain data.
9. No unbounded concurrency.
10. Every durable operation has idempotency/recovery semantics.
11. Every external operation has timeout/cancellation behavior.
12. Every Phase ends with tests.

---

# 29. First Codex execution

For the **first execution of this master prompt**, do NOT implement the whole roadmap.

Perform only:

```text
PHASE 0
PHASE 1
PHASE 2
```

That means:

1. freeze/copy DBML;
2. create architecture docs/ADRs;
3. create project skeleton;
4. create `pyproject.toml`;
5. create Docker/Compose baseline;
6. create typed settings/logging;
7. create async PostgreSQL infrastructure;
8. create Alembic migrations matching DBML;
9. add migration/DB/startup tests.

Do **not** implement:
- Telegram handlers;
- downloads;
- source adapters;
- jobs execution;
- ffmpeg transforms;
- Mirror;
- Gallery;
- HTTP API.

Those come in later phases.

The Telegram local-server integration is documented/configured now but implemented in Phase 7.

Docker image may already install ffmpeg/ffprobe and include capability smoke tooling, but do not implement the media pipeline yet.

---

# 30. First execution report

At the end, return a concise report with:

```text
CREATED
CHANGED
MIGRATIONS
TESTS
DOCKER
DB CONSTRAINTS VERIFIED
ARCHITECTURE DECISIONS
DEFERRED TO NEXT PHASE
RISKS / OPEN ISSUES
```

Also include exact commands to verify:

```text
install
lint
typecheck
test
alembic upgrade head
docker compose build
docker compose up
```

Do not claim a command passed unless it was actually executed.

If the environment cannot run Docker/GPU/PostgreSQL, state exactly what was verified statically and what remains an external smoke test.

---

# 31. Architecture invariants to preserve in every future phase

These are permanent unless the user explicitly changes them:

- Greenfield project.
- PostgreSQL is durable source of truth.
- One durable jobs engine.
- Source adapters are isolated.
- Media processing is centralized.
- FFmpeg/ffprobe are first-class infrastructure.
- NVENC is optional with CPU fallback.
- Separate external local `telegram-bot-api`.
- Telegram API executable is not bundled into app.
- No silent Telegram cloud fallback.
- Docker-first app.
- No Redis in initial architecture.
- Mirror/Gallery/API are modules, not foundations.
- One-process app topology is preferred until measured constraints justify splitting.
