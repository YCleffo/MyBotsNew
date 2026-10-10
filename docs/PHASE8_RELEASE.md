# Phase 8 release gate — 2026-10-10

Phase 6: FROZEN. Phase 7: FROZEN. Phase 8 code and disposable-database release
gate: PASS. Ready to implement Phase 8.1 Community Posts: YES.

The production flow uses the existing DownloadRequest, durable job engine, Media
Core, storage, ffprobe, delivery reconciler and Telegram delivery. YouTube is
registered ahead of Generic Web. `yt-dlp` is a replaceable fetch backend, pinned
at version `2026.08.19`; Node.js `24.19.0` runs its JavaScript challenge support.

## Evidence

| Gate | Result |
| --- | --- |
| Migration `0012_youtube_source` on fresh PostgreSQL | PASS |
| Frozen Phase 6/7 and Phase 8 offline suite | 132 passed, 7 optional live tests deselected |
| Watch URL, Shorts, video/audio/thumbnail/metadata and playlist against public YouTube | PASS |
| Completed live replay binary download and ffprobe | PASS |
| Real concurrent Shorts deduplication and request-specific origins | PASS |
| Available asset reuse and recovery after removing a test asset file | PASS |
| Real playlist total-size failure and cleanup of pending reservations | PASS |
| Real yt-dlp timeout and cancellation, including a spawned child process | PASS on Linux and Windows |
| Real local Bot API delivery to the owner chat | Video, audio, photo, Shorts and five ordered playlist items sent; Telegram file IDs stored |
| Ruff check, Ruff format, Pyright, `git diff --check` | PASS |
| Production Docker image build | PASS |

Transient public-network failures were observed during testing. The durable worker
retried a temporary yt-dlp failure and then delivered the playlist. The live tests
remain manually enabled and are not part of mandatory offline CI.

**Deployment boundary:** The populated `mybots` database was at migration `0005`
when this gate finished (137 users, 34 requests, 150 jobs). This gate used separate
disposable databases and did not migrate that database or start `mybots-app`.
