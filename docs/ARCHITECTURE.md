# MyBots System Architecture

## Overview

MyBots is a modular, production-grade media service engineered for reliable, high-fidelity media ingestion and delivery through Telegram, future HTTP APIs, and web clients.

```mermaid
graph TD
    A[Telegram User] -->|URL or Action| B[Telegram Ingress / Polling]
    B -->|Durable Append| C[(telegram.inbox_updates)]
    C -->|Dispatch| D[Telegram Router]
    D -->|Enqueue Job| E[(jobs.jobs Engine)]
    E -->|Claim with Lock| F[Job Workers]
    F -->|Resolve Content| G[Source Adapter]
    G -->|Access Orchestration| H[Source Access Layer]
    H -->|Anonymous First / Cookies| I[Remote Source Platform]
    G -->|Persist Metadata| J[(media Schema)]
    F -->|Parallel Fan-Out| K[Asset Acquisition]
    K -->|Store Media Files| L[Durable File Storage]
    F -->|Format Presentation| M[Result Presentation Builder]
    M -->|Enqueue Delivery| N[Delivery Reconciler]
    N -->|Bot API Gateway| A
```

---

## 1. Pipeline Stages & Architectural Flow

### 1.1 Ingress & Durable Inbox
- Updates received via Long Polling (`TelegramPollingClient`) or Webhook are recorded synchronously into PostgreSQL table `telegram.inbox_updates`.
- Update state and offset tracking ensure exactly-once dispatch semantics and survival across process restarts.

### 1.2 Durable Jobs Engine
- PostgreSQL 18 acts as the single, reliable queuing engine via tables `jobs.jobs` and `jobs.job_attempts`.
- Workers claim jobs using `SELECT ... FOR UPDATE SKIP LOCKED` inside short transactions.
- **Resource Isolation**: Independent worker partitions guarantee that slow background network operations cannot starve latency-critical operations (Telegram deliveries, callbacks, cleanup).
- **Concurrency & Deduplication**:
  - `dedupe_key`: Atomically deduplicates enqueues when an active job is already queued or running (e.g., repeated clicks on "Аудио").
  - `concurrency_key`: Employs transactional PostgreSQL advisory locks to guarantee that jobs sharing an execution resource (e.g. specific account lease) never execute concurrently.
  - `priority`: Ascending integer sorting ensures urgent user actions are serviced before batch acquisition.

### 1.3 Generic Source Registry & Adapters
- Adapters implement a source-neutral protocol. The system imposes no architectural upper bound on the number of supported external platforms.
- Each adapter declares its capabilities, URL matchers, and access policy (`ANONYMOUS_ONLY`, `ANONYMOUS_THEN_COOKIE_POOL`, or `COOKIE_POOL_ONLY`).

### 1.4 Generic Source Access Layer
- Authenticated requests are orchestrated by `SourceAccessService`, `AuthAttemptPlanner`, and `CookieProfileRegistry`.
- **Anonymous-First**: All requests attempt unauthenticated access first. Cookie pools are touched only when typed remote barriers mandate authentication.
- **Health State & Restart Durability**: Profile health (`HEALTHY`, `COOLDOWN`, `QUARANTINED`, `INVALID`) is tracked durably in PostgreSQL schema `sources.auth_profiles`.
- **Secret Isolation**: Cookie bodies and raw filesystem paths never enter the database, job payloads, logs, or user interfaces.
- **Resolve-to-Fetch Affinity**: When metadata is resolved with a specific profile, subsequent asset acquisition favors the same profile to guarantee access continuity.

### 1.5 Media Graph & Asset Acquisition Fan-Out
- Content resolution produces a media graph persisting canonical items, origins, collections, and deliverable assets.
- For collections (e.g. multi-item galleries, carousels, playlists), `DownloadJobHandler` executes a **bounded parallel acquisition fan-out**:
  - Concurrency is throttled via an asynchronous semaphore (`max_acquisition_concurrency`).
  - Total collection download size is enforced dynamically using `AcquisitionBudget`.
  - Parent job cancellation immediately terminates child download tasks.
  - Partial retries download only missing or failed assets, reusing already downloaded files.

### 1.6 Result Presentation & Delivery
- `ResultPresentationBuilder` transforms persisted media graph entities into a unified `ResultPresentation` DTO.
- Source labels are derived dynamically from `Source.title` (avoiding static closed maps).
- Captions format the source label as a clickable HTML link pointing to the user's original URL.
- Descriptions are normalized into a clean single line; long descriptions trigger the interactive "Описание" action.
- Action tokens are persisted in `telegram.action_tokens` with opaque random tokens, enforcing user ownership and expiration.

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

