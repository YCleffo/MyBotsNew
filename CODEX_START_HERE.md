# Codex — start here

MyBots currently contains the application core through Phase 7.

Phase 6 frozen. Phase 7 frozen. The final release gate passed on 2026-10-09 against
a fresh disposable PostgreSQL 18 database with no public HTTP or Telegram traffic.

## Frozen architecture

- Phase 6: Generic Web resolution, durable downloads, storage, probing and Media Core.
- Phase 7: Telegram polling, durable update deduplication, delivery intents,
  reconciliation and delivery through the shared durable job engine.
- Telegram transport remains replaceable and is not coupled to aiogram handlers.
- `telegram-bot-api.exe` is external and must never be downloaded or vendored here.

Before changing a frozen phase, read the architecture documents and run:

```powershell
.\scripts\test-phase7.ps1
```

The release script intentionally requires `MYBOTS_TEST_DATABASE_URL`; integration and
E2E gates must not be silently skipped.
It also requires ffmpeg and ffprobe and runs Alembic through head before DB tests.
The release run passed Ruff, Pyright and `git diff --check`.

Phase 8 YouTube integration passed its disposable-database release gate on
2026-10-10. It uses the existing Media Core and Telegram delivery pipeline,
with `yt_dlp` as a source acquisition backend. See `docs/PHASE8_RELEASE.md` for
the verified results and deployment boundary. Community Posts are Phase 8.1.
