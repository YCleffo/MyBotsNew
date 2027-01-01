# MyBots · Project documentation

[Русский](PROJECT.ru.md) · [Home](../README.md)

1. [Choose a deployment](#modes)
2. [Guides and permissions](#guides)
3. [Private chat commands](#commands)
4. [Sources and channel copies](#sources)
5. [Administration and reports](#access)
6. [Library and Mini App](#library)
7. [First start](#install)
8. [Settings and limits](#config)
9. [Request lifecycle](#pipeline)
10. [Video, GPU and home PC](#video)
11. [HTTP API and examples](#api)
12. [Logs and troubleshooting](#support)
13. [Upgrade, backup and rollback](#upgrade)
14. [Development and release checks](#dev)

<a id="modes"></a>

## Choose a deployment

MyBots accepts links in Telegram and returns available files with a source link labelled “Источник”. Each user can enable copying to a channel they manage. Use `/sources` to see which sites this installation supports.

| Goal | Compose files after `compose.yaml` | Data retained after delivery |
| --- | --- | --- |
| Bot on a VPS without a UI | `compose.telegram.yaml`, `compose.telegram-only.yaml` | History, logs and Bot API cache. Working files are released |
| Bot with a library | `compose.telegram.yaml` | A disk-backed library and PostgreSQL metadata |
| Bot, library and browser | `compose.telegram.yaml`, `compose.miniapp.yaml` | Library, app preferences, sessions and sharing links |

The first option is a starting point for a 4-core, 4 GB host. Capacity depends on video duration, transcoding, bandwidth and free space. Add `compose.gpu.yaml` for a local NVIDIA device. If a Bot API process already runs outside Docker, omit `compose.telegram.yaml` and configure its address. To process local attachments, give the app read access to the same Bot API files at identical paths.

For a Russian-speaking client, forward the [user TXT](../src/mybots/telegram/MyBots.txt). The [owner guide](../src/mybots/telegram/MyBots-Owner.txt) is separate. See [first start](#install) for a new instance and [backup and rollback](#upgrade) for an existing one.

<a id="guides"></a>

## Guides and permissions

In a private chat `/guide` sends one TXT file and `/guide_md` sends one Markdown file. Both are in Russian, encoded as UTF-8. The bot checks the recipient's role at delivery. Typing a role name as an argument grants no permissions.

| Recipient | Default file | Other options |
| --- | --- | --- |
| User | [Downloads, search, channels](../src/mybots/telegram/MyBots.md) | `/guide user` repeats the client guide |
| Active `admin` role | [Admissions and checks](../src/mybots/telegram/MyBots-Admin.md) | `/guide_md user` for forwarding |
| Owner identified by `TELEGRAM_OWNER_ID` | [Controls, reports and PC](../src/mybots/telegram/MyBots-Owner.md) | `/guide user` for forwarding |
| Any admitted role with the library enabled | Its own role guide | `/guide library` or `/guide_md library` for [library tasks](../src/mybots/telegram/MyBots-Library.md) |

When approval is required, an administrator checks `/tgn` and approves the numeric Telegram ID with `/approve ID`. Invitation links use `/start`. The `/me` response shows two identifiers. Use the numeric Telegram ID for account management and the internal UUID for source access lists.

<a id="commands"></a>

## Private chat commands

Send a single post URL to start. Separate multiple URLs with spaces, commas or newlines. The bot may remove the entire accepted message, including comments. Rejected or deferred links and attachments remain.

| Command or tag | Result |
| --- | --- |
| `/start`, `/help`, `/heph` | Show examples and the current URL limit. |
| `/me`, `/sources` | Show your IDs, enabled sites, channel keys and pauses in UTC. |
| `/video`, `/image`, `/photo`, `/cover`, `/all` | Append a URL to request video, images, cover art or all available attachments. |
| `/audio`, `/mp3` | Return the available audio track. Its format depends on the source. |
| `/file URL`, `URL @file`, `URL @media` | Send documents or override document mode with a preview once. |
| `URL @s`, `URL @m`, `URL @h`, `URL @max` | Use one preset per message. Default `@m` up to 720p, `@s` or `@fast` up to 360p, `@h` up to 1080p, `@max` best available within the size limit. |
| `/fileon`, `/fileoff` | Set the document default. Aliases are `/file_on`, `/file__on`, `/file_off`, `/file__off`. |
| `@video` · `@img` · `@audio` | Use one tag after the URL for the entire message. Video aliases `@vid @v @mp4`, image aliases `@image @photo @pic`, audio aliases `@mp3 @music`. |
| `URL @c`, `URL @circle`, `URL кружок` | Send one URL to get a video note with a source button. `URL @c 0:15 20` takes up to 20 seconds starting at 0:15. |
| `/circle 0:15 20` | Reply to a video, caption an attachment or append one URL. This takes 20 seconds from 0:15. Use seconds, MM:SS or HH:MM:SS. Duration is 1–60 seconds. |
| `/round`, `/note`, `/video_note`, `/circleon`, `/circleoff` | The first three alias `/circle`. The last two toggle automatic video notes for incoming videos. |
| `/search aurora`, `/yt aurora` | Return up to five YouTube results. Send the selected URL separately. |
| `/song Mango Mister Lambo` | Up to 160 characters without URLs. Artist and title can be in either order. Field labels and the album suffix are removed. |
| `/queue`, `/status`, `/history` | Show up to ten active or recent requests. Position is based on acceptance time across all active requests. |
| `/cancel`, `/cancel a1b2c3d4`, `/cancel_a1b2c3d4` | Cancel a single active download or choose a number in `/queue`. Delivered messages remain. |

Use `URL s` for a quick preview or `URL @file @h` for a document. The suffixes `s`, `m`, `h`, `max`, `fast`, `small`, `medium` and `high` work with or without `@`. The cap applies to the shorter side. The bot prefers a matching source stream, downscales larger video when needed and never upscales. Speed depends on the source, queue and Telegram.

For a slow request the bot edits one silent status with the current stage. Multi-link requests also show a request number. A carousel counts ready files. A batch counts processed links. Completion or cancellation schedules deletion. File size and retries affect wait time.

Result buttons may offer a video note, audio, cover or description. After a successful audio or video note delivery, only the selected button disappears. Other buttons remain usable on older messages. If both local storage and Telegram lack the video, the bot tries the original source again. Failed actions can be retried. A video note uses a 640 × 640 centre crop. Sending a video and a song separately does not start an editing job.

<a id="sources"></a>

## Sources and channel copies

Availability depends on the individual post, formats and site restrictions. Open the original by tapping the site name in the caption. Publish only material you have permission to share.

| Key and aliases | What to send |
| --- | --- |
| `youtube` · `yt` | A video, Short, finished stream, playlist or individual community post. A post can yield text, photos, a poll or a linked video. Request that video separately. |
| `instagram` · `inst` · `ig` | Post, Reel, shared link or carousel. Omit filters to preserve mixed photo and video order, up to 10 per group. An 11-item album splits into 9 and 2. Each group includes the source. Video stories require authorized access. |
| `vk` · `tiktok` (`tt`) | A public video or clip. Supported forms include VK `z` links, players with `oid` and `id`, and short TikTok URLs. Try the full video URL if a redirect fails. |
| `threads` (`th`) · `twitter` (`tw`, `x`) | A Threads media post or an X post containing video. |
| `rutube` (`rt`), `reddit` (`rd`), `pinterest` (`pin`), `facebook` (`fb`), `vimeo`, `twitch`, `dailymotion`, `ok`, `bilibili`, `likee` | Supported public video posts. Twitch accepts recordings and clips. Recording active streams is unavailable. |
| `spotify` (`sp`), `soundcloud` (`sc`), `yandex_music` (`ym`) | Direct track or collection links. Support depends on the adapter and configuration. The library can associate a link with a user's own file. |
| `generic_web` · `web` · `direct` | Direct file, PDF or static page with media. Pages requiring sign-in or JavaScript may return no result. |

**Track lookup.** `/song` matches text against Apple Music and Deezer. With the library enabled, it first checks your own sourced recordings. Reply to your own audio or include the command in its caption to return that same file with a source on an exact match. Without a supplied file or library hit, search returns links.

**Set up a channel**

1. Give the bot posting rights and confirm your own. Each user can select one channel per source.
2. Send `/bind inst @channel`. For a private channel reply to a forwarded post with `/bind inst` or provide its numeric ID. Shortcuts include `/bind_yt`, `/bind_inst`, `/bind_th`, `/bind_vk`, `/bind_tt`, `/bind_sp`, `/bind_ym` and `/bind_sc`.
3. Check `/mirrors` and enable `/mirroron inst`. New bindings start paused. After private delivery, the bot verifies the channel again and copies eligible new posts with their captions.
4. `/mirroroff inst` pauses copying. `/mirroron` or `/mirroroff` without a key affects all your bindings. `/unbind inst` removes a rule. Existing posts remain.

Video notes, gallery resends and results obtained with operator authorization are excluded. Check whether subscribers may see the original URL before enabling copying.

<a id="access"></a>

## Administration and reports

In private chat `/admin` lists available actions. ID means a numeric Telegram ID. Administrators can manage ordinary users. They cannot change their own access or manage the owner.

| Command | Effect |
| --- | --- |
| `/users`, `/tgn`, `/searchusername name` | Total and up to 25 users, pending admissions, search. |
| `/approve`, `/approve ID` | Create a single-use 24-hour invitation or approve by ID. |
| `/user ID`, `/user_off ID`, `/user_on ID` | View profile, block or restore access. Owners see extended statistics. |
| `/cookie`, `/log` | Inspect local profiles without contacting sites and view the logging level. |
| `/log 0` … `/log 3`, `/off`, `/on` | The owner sets the level, defers new submissions or releases deferred work. Owner submissions still run during maintenance. |
| `/mon`, `/moff` | Owner only, in full mode. Toggle audio and link archiving. |
| `/logs`, `/logs ID`, `/errors` | Owner only. View up to ten recent actions or errors. `/logs ID` filters by user. |
| `/stats`, `/stats 24h`, `/user ID` | Owner reports for the entire period, rolling 24 hours or a user's sources. |

**Owner exports.** Append `txt` or `csv` to a report, for example `/stats 24h csv`, `/user 123456789 txt` or `/errors csv`. CSV uses UTF-8 with a BOM and semicolon delimiters. Summaries cover the whole period. Action and error exports include up to 1,000 data rows. Times use UTC. One request can include several links and each link can yield several files. Channel copies are counted separately. Reports read from PostgreSQL.

<a id="library"></a>

## Library and Mini App

- `/app` or `/miniapp` opens the app. For desktop access use `/browser` or `/web`. The link is single-use, expires after five minutes and replaces the previous browser link.
- Caption an attachment or reply with `/save` to keep it. `/upload` opens device uploads. `/files` shows folders and storage. To associate your recording with a track, put one track URL in its audio caption.
- `/gallery` lists up to 12 recent files. Add a keyword to search. `/get 123456abcdef` or `/get_123456abcdef` retrieves a file using the gallery code. `/remux` repackages compatible video as MP4.
- `/music` and `/playlists` open the player and playlists. The editor supports segments, speed, volume, muting, EQ, rotation, crop and quality. Rendering runs as a background job.
- `/safe` opens the PIN vault. `/shares` manages share links. Choose expiry, optional view limits, password and download permissions. Revocation leaves previously downloaded copies intact.
- `/settings` controls layout, delivery format and retention of link messages. Telegram-only mode disables library access and imports. Existing library files remain. Downloads made while the library is disabled are never imported retroactively.

<a id="install"></a>

## First start

Use Docker with Compose and a checkout of this project. Run commands from its root. For an existing instance, start with the [upgrade procedure](#upgrade).

1. Create `.env` from the [template](../.env.example) only if missing. Windows users can run `.\scripts\init.ps1`. Prepare these directories on a new Linux installation.

```sh
mkdir -p runtime/cookies/instagram runtime/cookies/youtube
sudo install -d -m 0700 -o 10001 -g 10001 data/media data/tmp data/logs
```

2. Set a unique `POSTGRES_PASSWORD`, the `TELEGRAM_BOT_TOKEN` and the numeric `TELEGRAM_OWNER_ID`. For the Docker Bot API service also set `TELEGRAM_API_ID` and `TELEGRAM_API_HASH`. Stop any other instance using the same token. Use a separate database per bot.
3. These settings are a starting point for a small server without the UI. On Windows use `COMPOSE_FILE=compose.yaml;compose.telegram.yaml;compose.telegram-only.yaml`.

```dotenv
APP_ENV=production
COMPOSE_FILE=compose.yaml:compose.telegram.yaml:compose.telegram-only.yaml
MYBOTS_IMAGE=mybots:bot-v1
JOBS_CPU_CONCURRENCY=1
JOBS_NETWORK_CONCURRENCY=2
JOBS_PER_USER_CONCURRENCY=1
DOWNLOADS_MAX_ITEMS_PER_REQUEST=10
```

4. Build the app, start PostgreSQL and run migrations. The local Bot API starts as a dependency when its overlay is enabled.

```sh
docker compose config --quiet
docker compose build mybots-app
docker compose up -d --wait postgres
docker compose --profile maintenance run --rm --no-deps migrate
docker compose up -d --no-build --wait mybots-app
docker compose ps
docker compose exec -T mybots-app python -m mybots.diagnostics
```

5. Wait for `healthy` and `RUNNING`. Verify `telegram_only=true`, `webapp_enabled=false`, `poll_ready`, `get_me_ready` and `workers_ready`. Allow a full polling interval at startup. In a private chat, check `/me`, `/guide` and a small public URL pointing to your own file.

**Enable the UI.** Remove `compose.telegram-only.yaml`, set `APP_TELEGRAM_ONLY=false`, add `compose.miniapp.yaml` and build the full image. Set `WEBAPP_LINK_SECRET` to at least 32 characters. Set `WEBAPP_PUBLIC_URL` and `WEBAPP_PUBLIC_ORIGIN` to the same HTTPS origin, for example `https://media.example.org`. Proxy HTTPS to `127.0.0.1:18088` and preserve Host. For a temporary URL with `compose.tunnel.yaml`, leave both public settings empty. The separate `compose.ngrok.yaml` profile takes `NGROK_CONFIG_FILE` and a fixed public address.

<a id="config"></a>

## Settings and limits

Check the [settings models](../src/mybots/config.py), [.env.example](../.env.example) and [Compose](../compose.yaml). Defaults below precede local overrides. A variable in `.env` reaches the container only when Compose passes it through. Recreate affected services after environment changes.

| Settings | Purpose and defaults |
| --- | --- |
| `APP_ENV`, `APP_TELEGRAM_ONLY`, `APP_LOG_LEVEL`, `APP_RUN_FOREVER` | Environment, private-only mode, INFO logging and continuous operation of the standalone `python -m mybots` runtime. |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_PUBLISH_PORT` | Internal `postgres:5432`, host `127.0.0.1:55432`. Volume `postgres_data`. PostgreSQL 18. |
| `TELEGRAM_BOT_API_BASE_URL`, `TELEGRAM_BOT_API_LOCAL_MODE`, `TELEGRAM_POLL_TIMEOUT_SECONDS`, `TELEGRAM_REQUEST_TIMEOUT_SECONDS` | Telegram overlay uses `http://telegram-bot-api:8081` in local mode. Poll and request timeouts are 50 and 120 seconds. |
| `TELEGRAM_MAX_UPLOAD_BYTES`, `DOWNLOADS_MAX_ITEMS_PER_REQUEST` | 2,000,000,000 bytes per upload and 40 links. Request text is limited to 4,096 characters. An attached video note accepts up to 512 MiB input and 12 MiB output. |
| `DOWNLOADS_GENERIC_WEB_*`, `YOUTUBE_*` | Up to 50 page results or playlist items, 1.9 GB per file and 2 GB per URL. YouTube metadata and download timeouts are 60 and 3,600 seconds. |
| `JOBS_WORKER_ID`, `JOBS_POLL_INTERVAL_SECONDS`, `JOBS_LEASE_SECONDS`, `JOBS_HEARTBEAT_SECONDS` | Worker name, 0.5-second poll, 90-second lease and 20-second heartbeat. |
| `JOBS_RESOLVE_CONCURRENCY`, `JOBS_NETWORK_CONCURRENCY`, `JOBS_TELEGRAM_CONCURRENCY`, `JOBS_COMMAND_CONCURRENCY` | Resolution 2, fetching 4, Telegram 5, fast commands and their replies 2 slots each. |
| `JOBS_IO_CONCURRENCY`, `JOBS_CPU_CONCURRENCY`, `JOBS_GPU_CONCURRENCY`, `JOBS_PER_USER_CONCURRENCY`, `JOBS_ADAPTIVE_CONCURRENCY` | I/O 4, CPU 2, GPU 1, per user 2. Adaptation is on. Pools have separate limits. |
| `MEDIA_ROOT`, `MEDIA_TEMP_ROOT`, `MEDIA_FFMPEG_BIN`, `MEDIA_FFPROBE_BIN` | Persistent `/data/media`, temporary `/data/tmp`, executables `ffmpeg` and `ffprobe`. |
| `WEBAPP_HOST_PORT`, `WEBAPP_UPLOAD_MAX_BYTES`, `WEBAPP_USER_QUOTA_BYTES`, `WEBAPP_MAX_OPEN_REQUESTS` | Host port 18088, 1.9 GB upload, 20 GB quota, 10 open requests. |
| `WEBAPP_INIT_DATA_MAX_AGE_SECONDS`, `WEBAPP_SESSION_TTL_SECONDS` | The Mini App overlay accepts launch data for 600 seconds and sets an 86,400-second session lifetime. |
| `SOURCE_AUTH_COOKIE_ROOT`, `SOURCE_AUTH_INSTAGRAM_ALLOWED_USER_IDS`, `SOURCE_AUTH_YOUTUBE_ALLOWED_USER_IDS` | Read-only `/run/mybots/cookies` in Docker. Lists are JSON arrays of internal UUIDs and default to empty. |
| `SOURCE_AUTH_RESCAN_SECONDS`, `SOURCE_AUTH_MAX_PROFILES_PER_SOURCE`, `SOURCE_AUTH_MAX_COOKIE_FILE_BYTES`, `SOURCE_AUTH_PROFILE_MAX_CONCURRENCY` | Rescan every 30 seconds, up to 50 profiles per source, 256 KiB per file, one concurrent use per profile. |
| `SOURCE_AUTH_PROFILE_LEASE_SECONDS`, `SOURCE_AUTH_DEFAULT_COOLDOWN_SECONDS`, `SOURCE_AUTH_MAX_COOLDOWN_SECONDS` | 60-second lease, 300-second initial cooldown, 3,600-second maximum. |

**Source profiles.** Use only authorized sessions. The `./runtime/cookies` directory contains `youtube` and `instagram` subdirectories. Keep Netscape files outside Git. Check local state with `/cookie` and site pauses with `/sources`. Keep secrets, profiles, private URLs and database dumps out of reports. Restrict access to logs containing user IDs and public URLs.

<a id="pipeline"></a>

## Request lifecycle

1. `python -m mybots.bot` creates the [runtime](../src/mybots/bootstrap.py) and holds a PostgreSQL advisory lock for Telegram polling. [Ingress](../src/mybots/telegram/ingress.py) persists an update and its job before advancing the polling offset. Replaying the same update ID does not create another request.
2. The [router](../src/mybots/telegram/router.py) resolves the command and user. [Shared operations](../src/mybots/workspace/requests.py) check admission, limits and maintenance. One row in `downloads.requests` owns a row per URL in `downloads.request_items`. Deferred submissions appear in `downloads.deferred`.
3. Separate pools consume `download` for resolution and `asset_acquisition` for file retrieval from `default`. [Adapters](../src/mybots/sources/) describe content and variants. The `media` graph connects posts, collections, assets and origins. Retries can reuse completed assets.
4. The [delivery reconciler](../src/mybots/delivery/reconciler.py) plans results from available files, including partial successes. The [delivery handler](../src/mybots/delivery/handler.py) records the send boundary, Telegram acknowledgement and message IDs. Channels receive eligible copies after acknowledgement. [Progress messages](../src/mybots/telegram/progress.py) update independently.
5. `jobs.jobs` holds work and leases. `jobs.job_attempts` records attempts. Workers use short transactions with `SKIP LOCKED`. Fast commands and replies have a dedicated `commands` queue. Track lookup uses one `songs` worker. PostgreSQL handles the queue without a separate broker.

**Load.** `JOBS_MAX_CONCURRENCY` bounds the per-user setting. Pool-specific limits determine actual slots. Heartbeats must run at least twice per lease. [Pressure control](../src/mybots/jobs/pressure.py) limits new background work at 92% CPU or 80% memory. At 90% memory each regulated pool has one slot. Running jobs continue.

**Storage.** Telegram-only working files stay under `MEDIA_TEMP_ROOT/telegram-only` until acknowledgement or terminal cleanup. Cleanup retries every 30 seconds. Account separately for `telegram_bot_api_data`, database storage, logs and any existing library. A later button action may retrieve the video again using its Telegram file ID.

<a id="video"></a>

## Video, GPU and home PC

FFmpeg can remux compatible streams without re-encoding. For local NVENC add `compose.gpu.yaml`, keep `MEDIA_PREFERRED_VIDEO_BACKEND=auto` and verify `nvenc_ready`. Other preferences are `cpu` and `nvenc`. With `MEDIA_REQUIRE_GPU=true` unavailable NVENC prevents startup. Keep it `false` on a CPU-only VPS.

1. For optional PC assistance, add `compose.helper.yaml` on the VPS, configure the owner and set a dedicated `PC_TOKEN` of at least 32 characters. The overlay maps it to `MEDIA_HELPER_TOKEN`. Select `auto`. Proxy the private WSS path `/v1/video` to `127.0.0.1:18091`.
2. On the trusted PC create a separate `.env.pc` with `PC_SERVER=wss://gpu.example.org` using your hostname and the same `PC_TOKEN`. PostgreSQL and Telegram access stay on the server. Run the independent project.

```sh
docker compose --env-file .env.pc -f compose.pc.yaml up -d --build
docker compose --env-file .env.pc -f compose.pc.yaml logs --tail 20 video-worker
```

3. The owner checks `/pc_status`. `/pc_60` enables help for an hour, `/pc_on` allows an idle GPU and `/pc_auto` requires 15 seconds of inactivity. `/pc_off` stops forwarding. Restarting the bot resets consent.

For video notes and iPhone conversion, the PC receives **the entire original video with audio**, even for a short clip. Input and output are each limited to 256 MiB. One task runs at a time. The server processes work locally when the PC is unavailable. Check for `backend=helper` in logs. [Detailed setup in Russian](GPU.md).

<a id="api"></a>

## HTTP API and examples

Available when the Mini App is enabled. The [OpenAPI contract](../frontend/openapi.json) defines payloads, responses and parameters. Interactive Swagger pages are disabled. [Models](../src/mybots/workspace/contracts.py) reject unknown fields.

1. Fetch `GET /api/launch`. Call `POST /api/auth` with exactly one field, either `{"init_data":"<Telegram launch data>"}` or `{"ticket":"<single-use ticket>"}`. The browser stores the `__Host-mybots` cookie. Check the current account with `GET /api/me`.
2. All methods except GET and HEAD require the exact app `Origin` and `X-MyBots: 1`. Serve UI and API from one HTTPS origin. Send a known content length, up to 65,536 bytes for regular JSON. The middleware rejects `Transfer-Encoding`.
3. The following `POST /api/submit` body uses a placeholder URL and UUID. Substitute your own accessible URL and a new UUID. Reuse the same key when repeating that operation. The result includes `id` and `deferred`. Check `GET /api/queue?active=true` for progress.

```json
{"text":"https://example.org/video.mp4","action":"video","key":"2e1b6bc6-3a25-421e-b4d0-fcbadbae9fd2"}
```

4. Start an upload with `POST /api/uploads` and `{"name":"clip.mp4","size":1048576}`. Use the returned ID in `PUT /api/uploads/{key}?offset=0`, content type `application/octet-stream`, chunks up to the launch response's `chunk_size` (4 MiB). On interruption, read upload state and resume at `received`. A completed upload has an `asset`.

**All 52 operations**

| Method and path | Purpose |
| --- | --- |
| `GET /api/launch`, `POST /api/auth`, `GET /api/me`, `POST /api/logout` | Launch, login, profile and logout. `all_devices=true` revokes all sessions. |
| `PUT /api/preferences` | Save preferences. |
| `POST /api/safe/pin`, `POST /api/safe/unlock`, `POST /api/safe/lock`, `POST /api/safe/recover`, `POST /api/safe/reset` | Set PIN, unlock, lock, request recovery and reset the PIN. |
| `GET /api/admin`, `PATCH /api/admin`, `POST /api/admin/invite` | Overview, owner policy changes and invitations. |
| `GET /api/admin/people`, `POST /api/admin/people/{user_id}` | List users and manage access by internal UUID. Only the owner can promote or demote administrators. |
| `GET /api/sources`, `GET /api/channels`, `POST /api/channels` | List sources and manage channel bindings. |
| `POST /api/search`, `POST /api/submit`, `POST /api/send` | Search for videos, submit links or send selected library files to Telegram. |
| `GET /api/queue`, `POST /api/queue/{key}/retry`, `DELETE /api/queue/{key}`, `DELETE /api/edits/{key}` | View queue, retry, cancel a download or cancel editing. |
| `POST /api/library`, `GET /api/library/{asset}`, `PATCH /api/library` | Filter, retrieve file details or modify a selection. |
| `POST /api/library/{asset}/position`, `POST /api/library/{asset}/render` | Save playback position or start a render. |
| `GET /api/media/{asset}`, `POST /api/archive`, `GET /api/usage` | Stream, thumbnail or download, ZIP selection and usage. |
| `GET /api/collections`, `POST /api/collections`, `PATCH /api/collections/{key}`, `DELETE /api/collections/{key}` | Manage folders and playlists. |
| `GET /api/queries`, `POST /api/queries`, `DELETE /api/queries/{key}` | Manage saved queries. |
| `GET /api/bookmarks`, `DELETE /api/bookmarks/{key}` | List or delete bookmarks. |
| `POST /api/uploads`, `GET /api/uploads/{key}`, `PUT /api/uploads/{key}`, `DELETE /api/uploads/{key}` | Create, inspect, append to or discard an upload. |
| `GET /api/shares`, `POST /api/shares`, `PUT /api/shares/{key}`, `DELETE /api/shares/{key}` | List, create, update and revoke the current user's shares. |
| `POST /api/public`, `GET /api/public/{key}/{asset}` | Open a shared link and read an authorized asset. Share cookies are separate from user sessions. |

API errors include `code` and `detail`. On 401 reopen the app. Check permissions and Origin for 403, size for 413, Host for 421 and payload fields for 422. Back off on 429. On 503 check service and source availability.

<a id="support"></a>

## Logs and troubleshooting

The first three commands also work on Linux. Use Ctrl+C to stop following output in PowerShell.

```powershell
docker compose ps
docker compose exec -T mybots-app python -m mybots.diagnostics
docker compose logs --tail 100 -f mybots-app
.\scripts\logs.ps1 -Color
.\scripts\logs.ps1 -Kind errors -Tail 1000 -Color
.\scripts\logs.ps1 -Path .\data\logs\downloads.log -Once -NoColor
```

Compose maps `APP_JOURNAL_DIR=/data/logs` to `./data/logs`. `commands.log` contains commands without arguments, `downloads.log` records downloads, URLs and results, and `errors.log` contains errors. “Источник (сайт)” means the site homepage. The first event after UTC midnight rotates that journal. `APP_JOURNAL_BACKUPS` defaults to 14 archives per category. Rotation leaves the database and Docker logs intact. `/log` levels 0–3 map to ERROR, WARNING, INFO and DEBUG.

| Symptom | What to check |
| --- | --- |
| Бот молчит / No reply | Check `poll_ready`, `get_me_ready`, `workers_ready`, Bot API connectivity and duplicate pollers. Use a private chat in Telegram-only mode. |
| Очередь / Backlog | Compare `unprocessed_updates`, `queue_counts`, `oldest_pending_age_seconds` and `active_leases`. Check maintenance, site pauses and `worker_pressure` events. |
| `telegram_send_ambiguous` | Check the destination before resending. Telegram may have accepted the file before the connection dropped. |
| Альбом или канал / Album or channel | Remove filters, check slide availability, `/mirrors`, posting rights and copy eligibility. |
| Диск / Disk | Compare database, `./data/tmp`, `./data/media`, log and Bot API volume sizes. Check active retries and backups before cleanup. |
| Нет гида / Missing guide | Check `/me`, mode and role. For `asset_file_missing` verify `MyBots*.txt` and `MyBots*.md` in the installed package and rebuild. |
| `journal_file_unavailable` | Check that `./data/logs` exists and UID 10001 can write to it. |

<a id="upgrade"></a>

## Upgrade, backup and rollback

The current revision is [0021_miniapp](../migrations/versions/0021_miniapp.py). Startup checks schema compatibility. A separate service runs migrations.

1. Record the code revision, working image tag and ID, Compose file list and database revision. The owner can defer new downloads with `/off`. Wait for active processing to finish. When disabling the Mini App, stop its tunnel before changing Compose files.
2. Capture consistent database and `./data/media` backups, configuration and authorized profiles. Use a fresh filename each time. This example writes inside the container and copies to the host without passing a binary dump through terminal redirection.

```sh
docker compose stop mybots-app
docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -f /tmp/mybots-preupdate.dump'
docker compose exec -T postgres pg_restore --list /tmp/mybots-preupdate.dump
docker compose cp postgres:/tmp/mybots-preupdate.dump ../mybots-preupdate.dump
```

3. Keep the dump in a restricted folder outside the repository. Restore to a separate empty database using `pg_restore --exit-on-error --no-owner -d RESTORE_DB FILE.dump` with test server connection settings. Verify the revision, row counts and matching files. Remove the temporary container copy after verification.
4. Set a fresh `MYBOTS_IMAGE` tag and run the commands below for an existing stack with healthy dependencies. For a changed service topology, start dependencies as in [first start](#install).

```sh
docker compose build mybots-app
docker compose --profile maintenance run --rm --no-deps migrate
docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT version_num FROM public.alembic_version"'
docker compose up -d --no-deps --no-build --wait mybots-app
docker compose exec -T mybots-app python -m mybots.diagnostics
```

5. Verify queue state and private delivery. Resume deferred work with `/on` after maintenance. For a compatible schema, revert the image tag and recreate the app with `--no-build`. For different revisions, stop the candidate and connect the previous image to a separately restored database and matching library. Preserve the newer database to reconcile writes since the backup.

<a id="dev"></a>

## Development and release checks

Use Python 3.12, FFmpeg, ffprobe, Git and Node.js for local development. The UI image uses Node.js 24. Run these commands in an active virtual environment at the repository root.

```sh
python -m pip install -e ".[dev]"
python -m pytest -q -m "not live" --ignore=tests/integration --ignore=tests/e2e --ignore=tests/live
python -m ruff check --no-cache
python -m ruff format --check --no-cache
pyright
```

**Where to make changes**

- Commands and help live in [commands.py](../src/mybots/telegram/commands.py), permissions in [access.py](../src/mybots/workspace/access.py) and document selection in [guides.py](../src/mybots/telegram/guides.py). Update matching TXT and MD files together. Test [content](../tests/test_queue_and_songs.py) and [delivery by role](../tests/e2e/test_guides.py).
- Add adapters in [sources](../src/mybots/sources/), register them in [bootstrap.py](../src/mybots/bootstrap.py) and provide catalogue rows through [migrations](../migrations/versions/). Use fixtures for resolution, fetching and delivery, including errors and attribution.
- Database code lives in [models and repositories](../src/mybots/db/) and [migrations](../migrations/). Queue processing lives in [jobs](../src/mybots/jobs/). For schema changes update the runtime revision check and test both fresh installation and upgrades.
- The Mini App uses [FastAPI](../src/mybots/modules/api/), [shared services](../src/mybots/workspace/) and [Vue with TypeScript](../frontend/src/). After API changes refresh the contract, types and build.

```sh
python scripts/web_contract.py
npm --prefix frontend ci
npm --prefix frontend run contract
npm --prefix frontend run build
```

**Before release.** [CI](../.github/workflows/ci.yml) runs `.\scripts\test.ps1`. On Windows select a separate PostgreSQL test project with `COMPOSE_FILE`, `COMPOSE_PROJECT_NAME` and `MYBOTS_TEST_DOCKER_NETWORK`. To run integration tests directly, point `MYBOTS_TEST_DATABASE_URL` only at a disposable test database and run `python -m alembic upgrade head`. The full gate includes Docker, migration rehearsals, PostgreSQL tests, code checks and source archive verification. `-Fast` selects a subset. Network tests require explicit `-Live` or `-Live -TelegramLive`.

After deployment, verify private chat roles, cancellation, mixed albums, source attribution and a dedicated test channel. For the Mini App, check login, uploads and link revocation on target devices. Record the version, mode and scenarios actually tested.
