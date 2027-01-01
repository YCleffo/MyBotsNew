# Security Architecture & Threat Model

MyBots enforces multi-layered defense-in-depth across credential isolation, network communication, subprocess execution, and user interaction.

---

## 1. Secret Boundaries & Credential Handling

### 1.1 Cookie Secrets
- **Zero Storage in Database**: Cookie file contents and raw filesystem paths are NEVER persisted in PostgreSQL tables.
- **Zero Exposure in Job Engine**: Jobs reference only opaque identifiers: `AuthProfileRef(source_key, profile_id)`.
- **Read-Only Original Files**: Operators place cookie files in the designated directory; the application treats original files as read-only.
- **Temporary Execution Copies**: Subprocess operations (such as yt-dlp) receive an isolated copy created with restrictive permissions in a temporary directory. The temporary copy is guaranteed to be deleted in a `finally` block upon completion.
- **Excluded from Artifacts**: Docker images and source zip archives strictly exclude cookie files and the `runtime/` directory via `.dockerignore` and `.gitignore`.

### 1.2 Bot Tokens & Authentication
- Telegram Bot API tokens are loaded exclusively into memory from environment configuration and masked from all outputs.
- WebApp sessions use cryptographically secure token validation with HMAC-SHA256 signature verification.

---

## 2. Network & SSRF Defenses

When downloading remote content from external URLs:
- **Pinned Network Backend (`PinnedNetworkBackend`)**: Validates resolved target IP addresses before connecting.
- **Loopback & Private Network Blocking**: Connections to `127.0.0.0/8`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, link-local `169.254.0.0/16`, and IPv6 equivalents are rejected immediately.
- **DNS Rebinding Prevention**: Target IP is resolved and pinned throughout the HTTP request lifecycle.
- **Redirect Validation**: HTTP redirects are intercepted and re-validated against the same IP safety filters before being followed.

---

## 3. Subprocess & Filesystem Safety

- **No Shell Execution**: Subprocess runners (yt-dlp, ffmpeg) execute binaries directly with argument lists (`shell=False`), preventing command injection.
- **Resource Constraints**: Subprocesses run under strict timeout budgets, output stream byte limits, and process cancellation listeners that kill child process trees.
- **Path Traversal Protection**: All filesystem resolvers enforce canonical containment checks, rejecting `../` sequences and absolute paths attempting to escape the configured root.
- **Symlink Escape Mitigation**: Cookie file validation rejects symbolic links outright to prevent unauthorized access to host configuration files or credentials.

---

## 4. Telegram Callback Authorization & IDOR Prevention

- The router checks the active account, Telegram user, chat and original message ID before accepting a result button. A confirmed delivery allows use beyond the previous seven-day deadline. Unbound tokens retain their expiry.
- Successful audio or video note delivery consumes only its own token. Source recovery uses the owner's original request and the currently enabled source adapter with current access checks.

---

## 5. Structured Log Sanitization

The structlog processor `redact_sensitive_data` automatically scans all log events:
- Keys matching sensitive patterns (`bot_token`, `cookie`, `sessionid`, `csrftoken`, `auth_token`, `password`, `secret`) are masked as `[REDACTED]`.
- The application strips credentials, queries and fragments from HTTP URLs. It masks Telegram tokens in API paths, including file downloads, after rendering exception messages. The standard logging handlers also filter interpolated HTTP warnings and tracebacks.
