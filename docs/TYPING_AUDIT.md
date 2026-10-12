# Production `Any` audit

This inventory counts `Any` type references in `src/mybots` using Python AST `Name` nodes. Imports and comments are excluded. It describes the final source tree after the Source Access hardening work.

| Boundary | File | References | Why the external shape is dynamic |
|---|---|---:|---|
| Structured logging processor | `logging.py` | 1 | `structlog` calls processors with its logger object. |
| FFprobe JSON | `media/probe.py` | 6 | Subprocess JSON stream and format objects are decoded and normalized at this boundary. |
| Telegram HTTP JSON and multipart | `telegram/client.py` | 8 | Bot API responses and uploaded file handles enter and leave through the client. |
| Telegram Bot API gateway | `telegram/gateway.py` | 36 | Dynamic Bot API response dictionaries and multipart arguments are confined to the gateway. |
| Telegram update JSON | `telegram/models.py` | 13 | Untrusted Bot API update dictionaries are parsed into typed Telegram models. |
| yt-dlp JSON and options | `sources/backends/yt_dlp.py` | 3 | Extractor output and subprocess options are decoded at the runner boundary. |
| JSON-LD page data | `sources/generic_web/adapter.py` | 4 | Arbitrary website JSON-LD is traversed before normalization. |
| YouTube extractor JSON | `sources/youtube/adapter.py` | 9 | yt-dlp metadata and format arrays enter the source adapter. |
| YouTube format JSON | `sources/youtube/format_policy.py` | 8 | yt-dlp format records are inspected before a typed selector is produced. |
| Telegram response persistence | `db/repositories/delivery.py` | 3 | Raw Bot API response shape is parsed for file IDs before persistence. |
| **Total justified external boundary references** | | **91** | |

Unjustified internal `Any` references: **0**. Internal job payloads, source metadata, download options, and ORM JSONB fields use `JSONObject`. `JobService.enqueue` accepts `Mapping[str, object]` so it can reject non-JSON values at runtime, then serializes and decodes into `JSONObject` before creating a job. Strict Pyright, Ruff, and the no-suppression gate enforce this boundary in CI.
