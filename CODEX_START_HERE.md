# Codex — start here

MyBots currently contains the application core through Phase 7.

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

The next planned feature phase is Phase 8 — YouTube Adapter. It must reuse the existing
Media Core and Telegram delivery pipeline without introducing another queue or delivery
architecture.
