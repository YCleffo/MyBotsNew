# Testing Strategy & Release Gate

MyBots employs a unified, multi-tiered test pipeline. The local testing script (`scripts/test.ps1`) and the continuous integration workflow execute the identical release gate.

---

## Offline Mini App coverage

Use a disposable PostgreSQL database at the migration head and a checkout without
operator configuration. Set `MYBOTS_TEST_DATABASE_URL` to that database only.
The suite writes users, policies, media and jobs. Never point it at an existing service.

```powershell
python -m pytest -q tests/integration/test_miniapp.py tests/test_ytdlp_lifecycle.py
python -m pytest -q tests/test_logging_security.py tests/test_repo_hygiene.py
npm --prefix frontend run contract
npm --prefix frontend run build
```

API tests use real job handlers, PostgreSQL, local media and FFmpeg. Provider network
calls and Telegram sends use test doubles. The process lifecycle tests use a generated
silent WAV. The hygiene suite compares the checked-in OpenAPI snapshot to FastAPI.
Regenerate the snapshot from the current app before regenerating frontend types if the API changes.
See [MYBOTS_22](MYBOTS_22.md) for the separate browser and live verification boundaries.

## 1. Consolidated Release Gate

Every release candidate must pass the consolidated release gate:

```powershell
.\scripts\test.ps1
```

The gate enforces:
1. **Repository Hygiene**: Checks tracked cookie material, local `.env` secret values in source files, source archive contents, and whitespace (`git diff --check`).
2. **Forbidden Suppressions Gate**: Zero `type: ignore`, `pyright: ignore`, or `# noqa` in Python sources, tests, and migrations.
3. **Linting & Code Quality**: `ruff check src tests migrations scripts/release_gate.py` passes.
4. **Formatting Check**: `ruff format --check src tests migrations scripts/release_gate.py` passes.
5. **Strict Static Typing**: `pyright` strict analysis passes with 0 errors and 0 warnings across `src`, `tests`, and `migrations`.
6. **Offline Unit Tests**: All unit tests execute and pass without external network or database dependencies.
7. **Database Migrations Rehearsal**: Verifies fresh upgrades, populated 0018 with conflicting historical sources, published 0017 through 0014, and populated synthetic 0005 upgrades to HEAD.
8. **Integration & E2E Suites**: Creates a disposable PostgreSQL database and runs all tests marked `not live` by default.
9. **Docker**: Builds the production image, checks startup diagnostics, one-shot runtime, clean SIGTERM shutdown, read-only cookie mount, and absence of cookie material in the image.
10. **Local latency**: Measures p95 for durable inbox acceptance, enqueue-to-claim, callback database validation, and final asset availability to delivery job creation on the disposable database. The local targets are enforced; external source and Telegram network latency are excluded.

`-Fast` runs a smaller developer subset. `-Live` opts in to external source tests. `-Live -TelegramLive` opts in to Telegram tests when configured. On Windows, use a separate Compose PostgreSQL project and test credentials. Set `COMPOSE_FILE`, `COMPOSE_PROJECT_NAME`, and `MYBOTS_TEST_DOCKER_NETWORK` to the test project and its network. Migrations and the default suite run in Python 3.12 containers using a source-only snapshot. The gate verifies that the selected PostgreSQL service belongs to the test network before creating databases. The host runs Git hygiene tests separately. CI runs migrations and tests directly on Python 3.12.

---

## 2. Test Tiers

### 2.1 Offline Unit Tests
- Location: `tests/test_*.py`
- Executed automatically without any environment variables.
- Covers source access orchestrator, cookie validation, health state machines, presentation builders, callback queries, and resource isolation.

### 2.2 Integration Tests
- Location: `tests/integration/`
- Requires a disposable PostgreSQL instance specified by `MYBOTS_TEST_DATABASE_URL`.
- Exercises transactional job claiming, concurrency locking, deduplication, and database repositories.

### 2.3 End-to-End Pipeline Tests
- Location: `tests/e2e/` and integration pipeline tests.
- Exercises persisted media and delivery flows with controlled external boundaries.

### 2.4 Live External Network Tests (Opt-In)
- Location: `tests/live/`
- Requires explicit environment configuration to avoid flaky CI runs:
  - `MYBOTS_YOUTUBE_LIVE_TEST_URL`: Public video URL for live yt-dlp regression checks.
  - `MYBOTS_TELEGRAM_BOT_TOKEN` and `MYBOTS_TELEGRAM_CHAT_ID`: For actual live Telegram delivery checks.

---

## 3. Environment Variables Reference

| Variable | Description |
| :--- | :--- |
| `MYBOTS_TEST_DATABASE_URL` | PostgreSQL connection string for integration/E2E tests (e.g. `postgresql+asyncpg://mybots_app:secret@localhost:55432/mybots_test`) |
| `MYBOTS_YOUTUBE_LIVE_TEST_URL`| Real YouTube video URL for opt-in live extractor verification |
| `MYBOTS_INSTAGRAM_LIVE_TEST_URL` | Public Instagram post, Reel or carousel for the anonymous resolver and media fetch smoke |
| `MYBOTS_TELEGRAM_BOT_TOKEN` | Bot API token for live delivery testing |
| `MYBOTS_TELEGRAM_CHAT_ID` | Telegram chat ID for receiving test delivery artifacts |
| `SOURCE_AUTH_COOKIE_ROOT` | Custom path to local cookie directory during development |

Set `MYBOTS_INSTAGRAM_LIVE_TEST_URL` and run `python -m pytest tests/live/test_instagram_live.py` to check Instagram without a database or Telegram. Use a small public publication. The test inspects the downloaded media and uses ffprobe for video.
