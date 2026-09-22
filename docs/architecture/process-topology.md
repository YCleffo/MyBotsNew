# Process topology

```text
Windows host
├─ telegram-bot-api.exe --local        # external, already owned by the user
└─ Docker Desktop / WSL2
   └─ compose
      ├─ postgres                       # long-running
      ├─ migrate                        # one-shot Alembic job
      └─ mybots-app                     # long-running Python process
```

`mybots-app` reaches the host Telegram server through configurable `TELEGRAM_BOT_API_BASE_URL`; on Docker Desktop the default example uses `host.docker.internal:8081`.

The app receives only bot-facing Telegram configuration. `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` are for the external Telegram API executable and are deliberately not injected into the app container.

Phase 1 file sending will use HTTP multipart. Docker paths must not be passed to a Windows-native Telegram server as if they were shared local paths.
