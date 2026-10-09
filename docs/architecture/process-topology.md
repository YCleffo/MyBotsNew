# Process topology

```text
Windows host
├─ telegram-bot-api.exe --local        # external, already owned by the user
└─ Docker Desktop / WSL2
   └─ compose
      ├─ postgres                       # long-running
      ├─ migrate                        # one-shot Alembic job
      └─ mybots-app                     # polling + scheduler + durable worker
```

Compose starts `python -m mybots.bot`. That command creates one `Runtime`, including
the scheduler and worker, then starts polling. `mybots-app` reaches the host Telegram
server through configurable `TELEGRAM_BOT_API_BASE_URL`; on Docker Desktop the default
example uses `host.docker.internal:8081`. A token is required. Starting
`python -m mybots` separately would add another worker and is not part of this topology.
For worker-only operation without Telegram credentials, use `python -m mybots` instead
of the bot command; it registers no delivery handler and cannot claim delivery jobs.

The app receives only bot-facing Telegram configuration. `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` are for the external Telegram API executable and are deliberately not injected into the app container.

Media sending uses HTTP multipart. Docker paths are opened in the app container and
uploaded as bytes; paths are not passed to the Windows-native Telegram server.
