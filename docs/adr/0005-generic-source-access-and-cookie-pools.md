# ADR 0005 — Generic Source Access Layer & Cookie Pools

**Status:** Accepted

## Context
External platform adapters (YouTube, Instagram, etc.) frequently require authentication to access private, age-restricted, or rate-limited content. Hardcoding platform-specific credential settings, paths, or rotation mechanisms into core application logic severely hampers scalability and risks credential exhaustion.

## Decision
1. Implement a source-neutral `SourceAccessService`, `CookieProfileRegistry`, and `AuthAttemptPlanner` architecture.
2. Adopt an **anonymous-first** strategy by default (`ANONYMOUS_THEN_COOKIE_POOL`). Unauthenticated access is always attempted before consuming cookie accounts.
3. Organize credentials by source machine key under `runtime/cookies/{source_key}/` as standard Netscape HTTP cookie files with arbitrary filenames.
4. Persist profile operational health (`HEALTHY`, `COOLDOWN`, `QUARANTINED`, `INVALID`) in PostgreSQL (`sources.auth_profiles`) to survive process restarts and prevent stampedes.
5. Strictly isolate credentials: zero cookie values or filesystem paths in database, logs, job payloads, or Docker build images. Temporary execution copies are created for subprocess calls and removed immediately in `finally` blocks.
