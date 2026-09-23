# Telegram Mini App / WebApp Authentication & Security Architecture

## 1. Overview & Security Objectives

The MyBots Mini App authentication system provides a secure, framework-independent identity bridge between the Telegram WebApp client runtime and the MyBots greenfield backend.

### Primary Security Objectives:
1. **Cryptographic Integrity:** Strict server-side verification of Telegram-signed `initData` using HMAC-SHA256 to ensure data authenticity and tamper resistance.
2. **Replay Attack Resistance:** One-time usage and temporal bounding of `initData` payloads via cryptographic digest deduplication and strict `auth_date` expiry windows.
3. **Defense-in-Depth Session Storage:** Generation of high-entropy opaque bearer tokens (`secrets.token_urlsafe(32)`), storing exclusively SHA-256 hashes in `auth.webapp_sessions` so that a database snapshot disclosure never yields usable user session credentials.
4. **Zero-Leakage Logging:** Redaction of all bot tokens, HMAC signatures, secret keys, and raw authentication strings from logs, metrics, and error payloads.
5. **Separation of Concerns:** Zero framework lock-in. The `mybots.auth` package is decoupled from HTTP web frameworks (FastAPI/Starlette) and bot libraries (aiogram).

---

## 2. Telegram WebApp `initData` Validation Specification

When a user opens the Mini App inside Telegram, the Telegram client provides an `initData` query string to `window.Telegram.WebApp.initData`. The backend validates this string using the official Telegram Bot API specification:

### 2.1 Protocol Steps

```
Client (Mini App)                   Backend (MyBots Auth)
        |                                       |
        |--- POST /api/v1/auth/webapp --------->|
        |    { "init_data": "<raw_string>" }   |
        |                                       | [1. Parse query string]
        |                                       | [2. Extract & pop 'hash']
        |                                       | [3. Build data_check_string (sorted k=v)]
        |                                       | [4. secret_key = HMAC-SHA256("WebAppData", bot_token)]
        |                                       | [5. expected_hash = HMAC-SHA256(secret_key, data_check)]
        |                                       | [6. hmac.compare_digest(expected_hash, hash)]
        |                                       | [7. Validate auth_date (max age & clock skew)]
        |                                       | [8. Check init_data_hash for replay]
        |                                       | [9. Provision/fetch core.users]
        |                                       | [10. Issue session & SHA-256 token digest]
        |<-- 200 OK (session_token, csrf_token)-|
```

1. **Query Parsing:** The incoming query string is parsed preserving exact parameter strings.
2. **Signature Extraction:** The `hash` parameter is extracted and stripped from the parameter set.
3. **Data Check String:** Remaining parameters are sorted alphabetically by key and formatted as `f"{k}={v}"`, separated by line feeds (`\n` / `0x0A`):
   ```
   auth_date=1710000000\nquery_id=AA...\nuser={"id":12345678,...}
   ```
4. **Key Derivation:** The HMAC secret key is derived using the constant string `b"WebAppData"` and the secret Telegram Bot Token:
   $$\text{secret\_key} = \text{HMAC-SHA256}_{\text{key}=b\text{"WebAppData"}}(\text{bot\_token})$$
5. **Signature Computation:** The expected signature is computed over the UTF-8 encoded `data_check_string`:
   $$\text{signature} = \text{HMAC-SHA256}_{\text{key}=\text{secret\_key}}(\text{data\_check\_string})$$
6. **Constant-Time Verification:** The calculated hex signature is compared against the received `hash` using `hmac.compare_digest` to prevent timing attacks.
7. **Temporal Validation:**
   - $\text{now} - \text{auth\_date} \le \text{max\_age\_seconds}$ (default: 86,400s / 24 hours).
   - $\text{auth\_date} - \text{now} \le \text{future\_skew\_seconds}$ (default: 30s) to tolerate minor server clock drift while rejecting future-dated payloads.
8. **Bot Rejection:** The parsed JSON `user` payload is inspected to guarantee `is_bot` is not `true` (bots cannot authenticate).

---

## 3. Replay Attack Defenses

Even valid cryptographic signatures can be intercepted and replayed if not protected by freshness guarantees:

1. **InitData Digest Hashing:**
   Upon receiving `raw_init_data`, the backend computes:
   $$\text{init\_data\_hash} = \text{SHA-256}(\text{raw\_init\_data})$$
2. **Uniqueness & Deduplication Check:**
   The `auth.webapp_sessions` table maintains a unique partial/full index on `init_data_hash`.
   Before creating a session, the service queries `get_session_by_init_data_hash()`. If an existing active session is detected, the request is immediately rejected with `InitDataReplayError`.
3. **Temporal Bounding:**
   Expired `initData` strings cannot be reused after `max_age_seconds`. Combined with the unique hash constraint, an initData payload can only ever establish a single active session during its validity window.

---

## 4. Opaque Session Storage & Digest Hashing

### 4.1 Threat Model: Database Leak
If an attacker obtains an unauthorized read replica or database snapshot, raw session tokens must **never** be recoverable.

### 4.2 Two-Stage Token Derivation
1. **Raw Bearer Token:** Generated via OS cryptographically secure pseudorandom number generator:
   ```python
   raw_session_token = secrets.token_urlsafe(32)  # 256 bits of entropy
   ```
2. **Stored Hash Digest:**
   $$\text{token\_hash} = \text{SHA-256}(\text{raw\_session\_token})$$
   Only `token_hash` is written to `auth.webapp_sessions.token_hash`.
3. **Lookup & Verification:**
   On subsequent HTTP requests, the incoming bearer token is hashed via SHA-256 and matched against `token_hash` using the unique index.

### 4.3 Database Schema Reference (`auth.webapp_sessions`)

| Column | Type | Constraints | Purpose |
|---|---|---|---|
| `id` | `uuid` | PK | Primary surrogate identifier |
| `user_id` | `uuid` | FK (`core.users.id`) ON DELETE CASCADE | Domain user ownership |
| `token_hash` | `char(64)` | UNIQUE, NOT NULL | SHA-256 digest of session bearer token |
| `init_data_hash` | `char(64)` | UNIQUE, NOT NULL | SHA-256 digest of Telegram initData (replay defense) |
| `csrf_token_hash` | `char(64)` | NULLABLE | SHA-256 digest of CSRF token (for cookie auth) |
| `telegram_auth_date`| `timestamptz` | NOT NULL | Timestamp when Telegram signed the initData |
| `created_at` | `timestamptz` | NOT NULL | Session issue time |
| `last_seen_at` | `timestamptz` | NOT NULL | Last touched timestamp for sliding activity |
| `expires_at` | `timestamptz` | NOT NULL | Hard session expiry timestamp |
| `revoked_at` | `timestamptz` | NULLABLE | Revocation timestamp if terminated early |

---

## 5. Transport & Transport Security Policies

### 5.1 Bearer Header vs. Cookie Transport

MyBots supports two transport patterns for Mini App sessions:

#### Pattern A: `Authorization: Bearer <raw_session_token>` (Recommended for WebApps)
- **Advantages:** Simple to integrate with Telegram WebApp single-page applications; not subject to cross-site cookie restrictions in embedded webviews; immune to classic browser CSRF attacks.
- **Client Handling:** Store in memory or secure client session storage (e.g. within the WebApp JavaScript runtime).

#### Pattern B: Cookie Transport (`Set-Cookie: session=...`)
When browser cookies are used:
- Must specify `HttpOnly`: prevents XSS access to the token.
- Must specify `Secure`: guarantees cookies are only transmitted over TLS/HTTPS.
- In iframe Mini Apps (e.g. desktop Telegram client webviews), third-party cookie restrictions require `SameSite=None; Partitioned`.
- **Mandatory CSRF Protection:** If cookie transport is enabled, the backend issues a double-submit `csrf_token` or validates `X-CSRF-Token` headers matched against `csrf_token_hash`.

### 5.2 CORS (Cross-Origin Resource Sharing) Policy
- **Prohibit Wildcards:** Never allow `Access-Control-Allow-Origin: *` on authenticated routes.
- **Allowed Origins:** Strictly configure allowed origin domains matching the Mini App deployment URL (e.g., `https://app.mybots.example.com`).
- **Allowed Headers:** `Authorization`, `Content-Type`, `X-CSRF-Token`.
- **Exposed Headers:** None containing sensitive data.

### 5.3 Security Headers & Telegram WebView Framing
Because Telegram Mini Apps run inside WebViews or iframes:
1. **Content-Security-Policy (CSP):**
   ```http
   Content-Security-Policy: default-src 'self'; frame-ancestors https://web.telegram.org https://*.telegram.org; script-src 'self'; style-src 'self' 'unsafe-inline';
   ```
   *Note:* Do not use `X-Frame-Options: DENY` on the Mini App frontend page, as it prevents Telegram Web from rendering the Mini App. Use `frame-ancestors https://web.telegram.org https://*.telegram.org` instead.
2. **MIME Sniffing Prevention:**
   ```http
   X-Content-Type-Options: nosniff
   ```
3. **Referrer Policy:**
   ```http
   Referrer-Policy: strict-origin-when-cross-origin
   ```
4. **Transport Layer Security:**
   ```http
   Strict-Transport-Security: max-age=31536000; includeSubDomains; preload
   ```

---

## 6. Access Control Integration & Revocation

The WebApp auth layer interfaces directly with the access control subsystem:

1. **Atomic Provisioning:**
   When a new Telegram user authenticates via WebApp, `UserProvisioningService` acquires a PostgreSQL transaction advisory lock on `telegram_user_id`, atomically provisioning the `core.users` row, default `user` role in `core.user_roles`, and default settings in `core.user_settings`.
2. **Blocked User Invalidation:**
   If a user is marked `status = 'blocked'` or `deleted`, both `authenticate_init_data` and subsequent `authenticate_token` calls fail immediately with `UserBlockedAuthError`.
3. **Session Revocation:**
   - Single session logout: sets `revoked_at = now()` on the specific session row.
   - Global logout (e.g., security incident or password/role reset): `revoke_all_user_sessions(user_id)` revokes all active sessions for that user across all devices.
