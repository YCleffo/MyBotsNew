# Durable Jobs Engine Architecture

## Overview

The `jobs` module provides a single, durable PostgreSQL-backed queue engine for all asynchronous operations in MyBots (downloads, media transforms, delivery, maintenance).

There are no separate queue frameworks (no Celery, Redis, or RabbitMQ).

## Core Mechanisms

1. **Transactional Claim via `FOR UPDATE SKIP LOCKED`**:
   - `claim_next_job` selects the next eligible pending/retry job using `SELECT ... FOR UPDATE SKIP LOCKED`.
   - Conditions for claim:
     - `status IN ('pending', 'retry_wait')`
     - `available_at <= now()`
     - `(lease_until IS NULL OR lease_until < now())`
     - All dependencies in `jobs.job_dependencies` have succeeded.
     - Per-user concurrency limit is respected.
   - Ordering: `priority ASC, available_at ASC, created_at ASC`.

2. **Execution Outside the Claim Transaction**:
   - The claim transaction completes and commits immediately upon leasing the job.
   - Job execution occurs asynchronously in a dedicated worker task outside the database transaction.

3. **Lease Safety and Heartbeats**:
   - When claimed, a unique cryptographically secure `lease_token` is generated.
   - Running jobs periodically extend their lease via `heartbeat(job_id, lease_token)`.
   - Completion and failure require matching the active `lease_token`. A stale worker whose lease expired and was reclaimed cannot finish the job.

4. **Durable Retries**:
   - Retry schedules are persisted in PostgreSQL via `available_at`.
   - Backoff uses exponential delay with bounded symmetric jitter.
   - In-memory `sleep` is never used for durable retry state; the system safely survives application restarts.

5. **Lease Expiration and Recovery**:
   - Background `JobScheduler` periodically runs `reclaim_expired_leases`.
   - Stale running jobs whose leases expired have their attempts marked `lease_lost` and are reset to `retry_wait` if attempts remain, or `failed` if exhausted.

6. **Fairness**:
   - Per-user concurrency limits prevent any single user from monopolizing worker concurrency slots.

7. **Terminal reconciliation**:
   - The generic worker invokes a configured application observer in the same transaction
     as a job's terminal failure or cancellation. The observer maps failed download jobs
     to failed request items and recalculates their parent request; it maps failed delivery
     jobs to failed unsent delivery items. Retry-wait leaves domain records non-terminal.
   - Scheduler sweeps repair terminal outcomes from cancellation and lease recovery paths.
     The worker contains no download-specific or delivery-specific status branches.
