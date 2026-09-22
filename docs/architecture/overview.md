# MyBots greenfield architecture

MyBots starts from a clean architecture. The old backend is not a compatibility target.

Core dependency rule:

`bot -> application services -> source/media/delivery ports -> repositories -> PostgreSQL`

Cross-cutting infrastructure is composed in `bootstrap.py`. There is no global runtime/service locator.

Initial long-running processes are only:

1. `mybots-app` container;
2. PostgreSQL container;
3. the user's existing host-native `telegram-bot-api.exe` when local Telegram Bot API is needed.

`migrate` is a one-shot Compose service, not a server.
