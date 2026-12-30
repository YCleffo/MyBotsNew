# Source Access & Cookie Management

The Source Access Foundation provides a resilient, secure authentication and credential-management layer for external platform adapters.

---

## 1. Filesystem Directory Layout

In Docker, the host directory `runtime/cookies` is mounted read-only at `/run/mybots/cookies`. Instagram and YouTube have independent allowlists, `SOURCE_AUTH_INSTAGRAM_ALLOWED_USER_IDS` and `SOURCE_AUTH_YOUTUBE_ALLOWED_USER_IDS`. Each is a JSON array of internal MyBots user UUIDs. Both default to an empty list. Set an entry only for a person authorized to view the configured accounts' content. The worker checks the owning user and private chat before resolution and again before authenticated acquisition. Requests resolved anonymously never acquire a login during the download. Public search, Community posts and the public video catalog operate anonymously.

Instagram uses a shared queue key and a two-second gap between starts of application-level operations, including metadata refresh and CDN transfers. Redirects and individual extractor requests inside a single operation are outside this timer. Unsupported Instagram paths cannot fall through to generic page scanning.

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

The registry excludes invalid or fully expired files. Cached profiles age out when their last cookie expires, even between scans. A worker checks its isolated copy before passing it to the extractor. An unexpired cookie alone does not prove the session still works.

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
       ├───► RATE_LIMITED / CHALLENGE ─► Stop before using any account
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
       ├───► RATE_LIMITED ─────────────► Cool down and stop
       └───► CHALLENGE_REQUIRED ───────► Quarantine this profile and stop
```

Public videos and posts will **never touch or consume cookie accounts** even if multiple valid profiles are present.

Instagram uses the same cookie pool under `runtime/cookies/instagram/`. Public posts and reels start anonymously. A sign-in requirement can use an operator-configured Netscape session that is authorized to view the content. Links to individual video Stories require such a session from the start. Private-content denials and account challenges stop the request. Instagram's yt-dlp Story extractor currently returns video entries.

The media jobs store the canonical Instagram link and carousel member ID. A worker refreshes ephemeral media URLs through yt-dlp. Sibling jobs can reuse a fresh public carousel lookup for 15 seconds in the same process. The cache holds up to eight public carousels and discards the entry on HTTP errors. Authenticated lookups stay outside this cache. The media CDN receives no operator credentials.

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
| `INVALID` | Rejected credentials | Excluded until the operator replaces the file |

Because health state is durable in PostgreSQL:
- Container or process restarts will **not** reset cooldowns and will not cause immediate retry stampedes against rate-limited accounts.
- When all profiles are in active cooldown and retry budget permits, jobs schedule a durable retry at the earliest eligible cooldown time.
- Instagram shares a PostgreSQL cooldown across metadata, share links and media CDN requests. A 429 stops the request. The worker honors `Retry-After` in seconds or HTTP-date form up to seven days, including delays longer than the local backoff. A missing or unusable delay defaults to 60 seconds. For yt-dlp the header is available only when the extractor includes it in its error output.
- An explicit anonymous rate limit stops the request before cookie access. A challenge ends the current attempt, quarantines the affected account if any, and pauses Instagram for `SOURCE_AUTH_MAX_COOLDOWN_SECONDS` by default. Check the account directly on the platform. The worker never switches accounts in response to a challenge or rate limit.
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
1. Renew the session through the platform and prepare a fresh Netscape export in a private staging directory on the same filesystem. Keep staging files and backups outside the watched source directory.
2. Atomically replace `runtime/cookies/{source_key}/{filename}` using the existing filename and a fresh modification timestamp. The revision uses file size and modification time. The worker never writes to the operator's file.
3. The next access after `SOURCE_AUTH_RESCAN_SECONDS` (default 30 seconds) discovers the new revision. Replacement clears an invalid state, including after a restart. Active cooldowns and quarantine remain in effect. Results from the previous revision cannot overwrite the replacement's health once the new revision is recorded.

### Troubleshooting
- **All profiles cooling down**: The system raises a retryable failure with backoff until the earliest expiration.
- **File ignored**: Verify the Netscape header, tab-delimited records and cookie expiration locally. Keep cookie data out of tickets and logs.
