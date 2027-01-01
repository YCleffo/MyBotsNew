# MyBots System Architecture

## Overview

MyBots shares its PostgreSQL job pipeline between Telegram and an optional FastAPI and Vue Mini App. See [runtime modes](PROJECT.en.md#modes) and the [API reference](PROJECT.en.md#api).

```mermaid
graph TD
    A[Telegram User] -->|URL or Action| B[Telegram Ingress / Polling]
    B -->|Durable Append| C[(telegram.updates)]
    C -->|Dispatch| D[Telegram Router]
    D -->|Enqueue Job| E[(jobs.jobs Engine)]
    E -->|Claim with Lock| F[Job Workers]
    F -->|Resolve Content| G[Source Adapter]
    G -->|Access Orchestration| H[Source Access Layer]
    H -->|Anonymous First / Cookies| I[Remote Source Platform]
    G -->|Persist Metadata| J[(media Schema)]
    F -->|Persist child jobs| K[Asset Acquisition]
    K -->|Store Media Files| L[Temporary workspace or library]
    F -->|Format Presentation| M[Result Presentation Builder]
    M -->|Enqueue Delivery| N[Delivery Reconciler]
    N -->|Bot API Gateway| A
```

---

## 1. Pipeline Stages & Architectural Flow

### 1.1 Ingress & Durable Inbox
- Telegram polling updates are recorded in PostgreSQL table `telegram.updates` before routing.
- Durable update state and offset tracking allow processing after a restart. External Bot API calls may be repeated if a process stops after Telegram accepts a request but before the local transaction commits.

### 1.2 Durable Jobs Engine
- PostgreSQL 18 acts as the single, reliable queuing engine via tables `jobs.jobs` and `jobs.job_attempts`.
- Workers claim jobs using `SELECT ... FOR UPDATE SKIP LOCKED` inside short transactions.
- **Resource Isolation**: Independent worker partitions guarantee that slow background network operations cannot starve latency-critical operations (Telegram deliveries, callbacks, cleanup).
- **Concurrency & Deduplication**:
  - `dedupe_key`: Atomically deduplicates enqueues when an active job is already queued or running (e.g., repeated clicks on "Аудио").
  - `concurrency_key`: Restricts job execution concurrency; Source Access has its own distributed profile lease.
  - `priority`: Ascending integer sorting ensures urgent user actions are serviced before batch acquisition.

### 1.3 Generic Source Registry & Adapters
- Adapters implement a source-neutral protocol. The system imposes no architectural upper bound on the number of supported external platforms.
- Each adapter declares its capabilities, URL matchers, and access policy (`ANONYMOUS_ONLY`, `ANONYMOUS_THEN_COOKIE_POOL`, or `COOKIE_POOL_ONLY`).

### 1.4 Generic Source Access Layer
- Authenticated requests are orchestrated by `SourceAccessService`, `AuthAttemptPlanner`, and `CookieProfileRegistry`.
- **Anonymous-First**: Adapters with `ANONYMOUS_THEN_COOKIE_POOL` attempt unauthenticated access first. `COOKIE_POOL_ONLY` adapters use credentials immediately.
- **Health State & Restart Durability**: Profile health (`HEALTHY`, `COOLDOWN`, `QUARANTINED`, `INVALID`) is tracked durably in PostgreSQL schema `sources.auth_profiles`.
- **Secret Isolation**: Cookie bodies and raw filesystem paths never enter the database, job payloads, logs, or user interfaces.
- **Resolve-to-Fetch Affinity**: When metadata is resolved with a specific profile, subsequent asset acquisition favors the same profile to guarantee access continuity.

### 1.5 Media Graph & Asset Acquisition Fan-Out
- Content resolution produces a media graph persisting canonical items, origins, collections, and deliverable assets.
- For collections, `DownloadJobHandler` persists the media graph and enqueues one `asset_acquisition` job per asset. Network workers claim child jobs independently.
- A database lock enforces the total collection size as children finish. Job retries reuse completed assets, and terminal reconciliation aggregates partial success or failure into the request item.
- Audio callbacks enqueue CPU derivation and dependent Telegram send jobs. Telegram file IDs are cached per asset in `delivery.telegram_file_cache`.

### 1.6 Result Presentation & Delivery
- `ResultPresentationBuilder` transforms persisted media graph entities into a unified `ResultPresentation` DTO.
- Source labels are derived dynamically from `Source.title` (avoiding static closed maps).
- Captions format the source label as a clickable HTML link pointing to the user's original URL.
- Descriptions are normalized into a clean single line; long descriptions trigger the interactive "Описание" action.
- Telegram stores opaque button identifiers in messages. The bot checks `telegram.action_tokens` against the owner, chat and original delivery. Completion of an audio or video note job consumes the selected token and queues a `telegram_buttons` edit in one transaction. Edits serialize by original delivery and rebuild the keyboard from the remaining tokens on every retry.
- If the file is missing locally and Telegram cannot return it, the bot resolves the original publication again and stages only the selected video for processing. Recovery does not mirror or archive a new copy.

---

## 2. Dependency Directions & Architectural Boundaries

Strict layer separation is maintained across the repository:

1. **Source Adapters**:
   - MUST NOT import or invoke Telegram Bot API.
   - MUST NOT write directly to PostgreSQL database tables.
   - MUST NOT access raw cookie filesystem structures directly.
   - MUST NOT define queue policies or FFmpeg encoding logic.
2. **Generic Fetch Backends (`YtDlpRunner`, `HttpFetchBackend`)**:
   - Subprocess and network wrappers MUST NOT hardcode platform-specific semantics (e.g. no YouTube-specific error strings in generic runners).
   - Errors are classified into generic transport-neutral types (`YtDlpExecutionError`, `SourceAccessFailureKind`).
3. **Core Domain**:
   - Core domain models carry only opaque identifiers (`AuthProfileRef`, `token`), never secret strings, cookie jar objects, or filesystem paths.

For details on Telegram Mini App client authentication and session isolation, see [WebApp Authentication Specification](WEBAPP_AUTH.md).
The remaining dynamic external data boundaries are inventoried in [Production `Any` audit](TYPING_AUDIT.md).

