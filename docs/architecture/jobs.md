# Durable jobs

`jobs.jobs`, `jobs.job_dependencies`, and `jobs.job_attempts` are the one durable job model for downloads, media transforms, delivery, cleanup, and later modules.

PostgreSQL is the queue persistence layer. Future claiming code must use transactional `FOR UPDATE SKIP LOCKED`, leases, heartbeats, persisted `available_at` retry scheduling, idempotency keys, and durable cancellation.

Do not create separate download/remux/mirror queue frameworks.
