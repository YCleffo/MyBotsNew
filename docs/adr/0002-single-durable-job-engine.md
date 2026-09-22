# ADR 0002 — One durable job engine

**Status:** Accepted

All asynchronous work shares one PostgreSQL-backed job model. Job type and resource class distinguish network/CPU/GPU/Telegram work. Retries are timestamps in persistent state, not sleeping in-memory tasks.
