# ADR 0003 — Local Telegram Bot API remains an external process

**Status:** Accepted

The Bot API runs separately from the MyBots application image. The host-native Windows executable and a separate [Compose service](../OPERATIONS.md#local-bot-api-in-docker) are supported. Choose one per deployment. MyBots talks to the server over a configurable HTTP base URL.

For first migration of an existing bot from Telegram cloud Bot API to the local server, perform Telegram `logOut` as an explicit one-time setup action. Never call it on every app startup.

Delivery uses multipart upload instead of assuming Windows and Docker share identical file paths.
