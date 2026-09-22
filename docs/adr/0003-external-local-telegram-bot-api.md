# ADR 0003 — Local Telegram Bot API remains an external process

**Status:** Accepted

The user's existing `telegram-bot-api.exe` stays outside the MyBots Docker image. MyBots talks to it over a configurable HTTP base URL. The executable is never downloaded or built by this repository.

For first migration of an existing bot from Telegram cloud Bot API to the local server, perform Telegram `logOut` as an explicit one-time setup action. Never call it on every app startup.

Phase 1 delivery uses multipart upload instead of assuming Windows and Docker share identical file paths.
