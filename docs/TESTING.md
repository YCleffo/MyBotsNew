# Testing Strategy & Release Gate

MyBots employs a unified, multi-tiered test pipeline. The local testing script (`scripts/test.ps1`) and the continuous integration workflow execute the identical release gate.

---

## 1. Consolidated Release Gate

Every release candidate must pass the consolidated release gate:

```powershell
.\scripts\test.ps1
```

The gate enforces:
1. **Repository Hygiene**: Excludes untracked secrets, uncommitted temporary files, and trailing whitespace (`git diff --check`).
2. **Forbidden Suppressions Gate**: Zero instances of `# type: ignore` and `# pyright: ignore` across the repository.
3. **Linting & Code Quality**: `ruff check .` passes with zero violations.
4. **Formatting Check**: `ruff format --check .` passes.
5. **Strict Static Typing**: `pyright` strict analysis passes with 0 errors and 0 warnings across `src`, `tests`, and `migrations`.
6. **Offline Unit Tests**: All unit tests execute and pass without external network or database dependencies.
7. **Database Migrations Rehearsal**: Verifies `0014 -> HEAD` upgrade and `fresh -> HEAD` deployment against disposable test databases.
8. **Integration & E2E Suites**: Runs database-backed pipeline tests when `MYBOTS_TEST_DATABASE_URL` is provided.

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
- Location: `tests/e2e/`
- Validates the entire flow from Telegram update ingestion to media delivery using a simulated local Bot API gateway.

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
| `MYBOTS_TELEGRAM_BOT_TOKEN` | Bot API token for live delivery testing |
| `MYBOTS_TELEGRAM_CHAT_ID` | Telegram chat ID for receiving test delivery artifacts |
| `SOURCE_AUTH_COOKIE_ROOT` | Custom path to local cookie directory during development |
