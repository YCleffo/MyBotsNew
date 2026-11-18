# Source Access & Cookie Management

The Source Access Foundation provides a resilient, secure authentication and credential-management layer for external platform adapters.

---

## 1. Filesystem Directory Layout

Credentials are organized by source machine key under a generic root directory:

```text
runtime/cookies/
    youtube/
        account-01.txt
        secondary.cookies
        user_sess
    instagram/
        work-session
        profile_backup.txt
    reddit/
        main-acc
    x/
        feed-acc-01
```

### Discovery Rules
1. **Source Key**: The immediate directory name determines the platform (`runtime/cookies/{source_key}/`).
2. **Arbitrary Filenames**: File names and extensions have no business meaning and may be named arbitrarily.
3. **No Subdirectories**: Only regular files directly inside the source directory are scanned; nested directories are ignored.
4. **Symlink Prohibition**: Symlinks are strictly rejected to prevent directory traversal and unauthorized file exposure.
5. **Security Bounds**: File size must not exceed `SOURCE_AUTH_MAX_COOKIE_FILE_BYTES` (default 262144 bytes). The reader rejects symlinks and checks the opened file's identity before copying bounded content.

---

## 2. Netscape Cookie Format & Validation

Supported credential files follow the standard Netscape/Mozilla HTTP cookie format:

```text
# Netscape HTTP Cookie File
# https://curl.haxx.se/rfc/cookie_spec.html
.example.com    TRUE    /    TRUE    2147483647    sessionid    <secret>
#HttpOnly_.example.com    TRUE    /    TRUE    2147483647    csrftoken    <secret>
```

Before a profile is registered as eligible:
- File is a regular file within the source root (not a symlink).
- File size is within limits.
- Netscape syntax parses successfully (including `#HttpOnly_` entries).
- Contains at least one valid, unexpired cookie entry.

Corrupted or invalid files are marked invalid and skipped without degrading the remaining pool.

---

## 3. Anonymous-First Strategy

Adapters operating under `ANONYMOUS_THEN_COOKIE_POOL` follow strict anonymous-first semantics:

```text
Incoming Content Request
       │
       ▼
Attempt anonymous resolution
       ├───► Success ──────────────────► Proceed pipeline (Cookies untouched)
       │
       ▼
Typed Access Failure
       ├───► NOT_FOUND / REMOVED ──────► Terminal error (No cookie rotation)
       ├───► NETWORK failure ──────────► Durable retry (No pool exhaustion)
       │
       ▼
AUTH_REQUIRED / PRIVATE_OR_RESTRICTED
       │
       ▼
Select eligible cookie profile
       ├───► Success ──────────────────► Proceed pipeline (Affinity preserved)
       │
       ▼
Profile Failure
       ├───► AUTH_EXPIRED ─────────────► Mark INVALID ──► Next profile
       ├───► RATE_LIMITED ─────────────► Set COOLDOWN ──► Next profile
       └───► CHALLENGE_REQUIRED ───────► QUARANTINE ────► Next profile
```

Public videos and posts will **never touch or consume cookie accounts** even if multiple valid profiles are present.

Instagram uses the same cookie pool under `runtime/cookies/instagram/`. Public posts and reels start anonymously. A sign-in requirement can use an operator-configured Netscape session that is authorized to view the content. Links to individual video Stories require such a session from the start. Private-content denials and account challenges stop the request. Instagram's yt-dlp Story extractor currently returns video entries.

The media jobs store the canonical Instagram link and carousel member ID. A worker refreshes the ephemeral media URLs through yt-dlp before downloading. Credentials stay with the metadata extractor and are never sent with media CDN downloads.

---

## 4. Opaque Profile Identifiers & Secret Isolation

Raw filesystem paths and cookie values are operator secrets. To prevent leakage:
- Files are assigned a deterministic opaque profile ID derived from `sha256(source_key + ":" + filename)`.
- Internal jobs, logs, and database records reference only `AuthProfileRef(source_key, profile_id)`.
- **Absolute filesystem paths and cookie bodies are NEVER stored in PostgreSQL, logs, exception traces, or job payloads.**
- Subprocess operations (such as yt-dlp) receive a temporary, restricted copy of the cookie file in a secure temporary directory, which is guaranteed to be deleted upon operation completion.

---

## 5. Health Model & Restart Durability

Operational profile health is persisted in PostgreSQL table `sources.auth_profiles`:

| State | Description | Selection Policy |
| :--- | :--- | :--- |
| `UNKNOWN` | Newly discovered profile, unverified | Eligible (ranked after HEALTHY) |
| `HEALTHY` | Successfully authenticated an operation | Top priority for selection |
| `COOLDOWN` | Temporarily rate-limited; backoff active | Skipped until `cooldown_until` expires |
| `QUARANTINED`| Challenge / captcha required | Long cooldown applied; skipped |
| `INVALID` | Expired credentials or corrupt format | Excluded from selection permanently |

Because health state is durable in PostgreSQL:
- Container or process restarts will **not** reset cooldowns and will not cause immediate retry stampedes against rate-limited accounts.
- When all profiles are in active cooldown and retry budget permits, jobs schedule a durable retry at the earliest eligible cooldown time.
- Instagram treats an unqualified HTTP 429 as source-wide. Resolution and CDN acquisition share a bounded PostgreSQL cooldown. An account challenge during an authenticated attempt quarantines that profile. An anonymous challenge stops the request before cookie access.
- Instagram uses the cookie pool only for request owners listed in `SOURCE_AUTH_INSTAGRAM_ALLOWED_USER_IDS`. Set this to a JSON array of MyBots user UUIDs. The default empty list gives all users anonymous Instagram access. Add only users who are authorized to receive content visible to the configured accounts.

---

## 6. Selection Policy & Concurrency

When selecting an eligible profile:
1. **Affinity First**: If a `preferred_profile_id` was established during resolution and is eligible, it is selected.
2. **Healthy Priority**: `HEALTHY` profiles are preferred over `UNKNOWN`.
3. **Fair Load Balancing**: Distributes requests across accounts with the lowest consecutive failures and least recent usage.
4. **Concurrency Guard**: Each profile has a process semaphore (`SOURCE_AUTH_PROFILE_MAX_CONCURRENCY`, default `1`) and a PostgreSQL lease with a heartbeat (`SOURCE_AUTH_PROFILE_LEASE_SECONDS`, default `60`). Separate workers cannot use the same profile at once; a crashed worker's lease expires.

---

## 7. Hot Reload & Operator Procedures

### Adding or Updating Cookies
Operators can update cookie files without restarting the application:
1. Place the new Netscape file into `runtime/cookies/{source_key}/{filename}`.
2. Within `SOURCE_AUTH_RESCAN_SECONDS` (default 30 seconds), the engine discovers the new file.
3. If replacing an existing file, changing its material revision triggers re-validation and resets failure counters, including after a process restart. Replace the file atomically and keep the source directory private to the operator.

### Troubleshooting
- **All profiles cooling down**: The system raises a retryable failure with backoff until the earliest expiration.
- **Corrupt file warnings**: Check logs for `cookie_file_invalid`. Verify that the file begins with the Netscape header and contains tab-delimited records.
