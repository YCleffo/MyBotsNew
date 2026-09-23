# Download Requests Architecture

## Overview

The `downloads` module captures user intent and transforms raw message text into persisted, structured work units.

## Core Invariants

1. **Telegram Update Idempotency**:
   - `downloads.requests.telegram_update_id` is guarded by a UNIQUE database constraint.
   - When a Telegram update is replayed, `create_request` returns the existing aggregate record without duplicating work units (`created=False`).

2. **URL Extraction**:
   - Pure, deterministic function `extract_urls(text, max_items)`.
   - Strips leading and trailing punctuation (brackets, quotes, commas, trailing periods).
   - Deduplicates identical URLs while strictly preserving original ordering.
   - Caps the count to `DOWNLOADS_MAX_ITEMS_PER_REQUEST`.
   - Rejects non-HTTP/HTTPS protocols.

3. **URL Hashing**:
   - `compute_url_hash(url)` produces a canonical 64-character lowercase SHA-256 digest.
   - Normalization: lowercases scheme and netloc, normalizes path, and strips fragments.

4. **State Machine & Aggregate Transitions**:
   - Strict transition rules prevent illegal status changes (e.g. moving from terminal `completed` back to `running`).
   - Aggregate status calculation determines the parent `DownloadRequest` status deterministically from individual item statuses.

5. **Durable Cancellation**:
   - When a request is cancelled, completed items remain intact, while pending and running items transition to `cancelled`.
   - The request receives a persistent `cancelled_at` timestamp.
