# Source Registry Architecture

## Overview

The `SourceRegistry` maintains the registry of media source adapters in Python code and mediates between database-persisted source definitions (`sources.sources`) and concrete `SourceAdapter` implementations.

## Core Rules

1. **Code-Level Registration Only**:
   - Adapters are registered explicitly in Python code (`registry.register(...)`) during application bootstrap.
   - The registry is frozen after bootstrap to lock against runtime tampering.
   - Dynamic imports such as `importlib.import_module(db_row.adapter_key)` are strictly forbidden.

2. **Database Row Validation**:
   - The registry validates that every database source row references an adapter key that exists in code.
   - If an unknown adapter key is present in the database, `SourceRegistryError` is raised immediately.

3. **Deterministic URL Matching**:
   - `registry.match_source(url, db_sources)` filters for enabled sources and sorts them in ascending `sort_order` order.
   - The first matching adapter for an enabled source is returned along with the database `Source` row.
   - Disabled sources are skipped.

4. **Security & Configuration**:
   - `sources.sources.public_config` contains public capabilities and configuration only.
   - Credentials, cookies, and OAuth tokens are never stored in `public_config`.

## YouTube registration

Migration `0012_youtube_source` seeds `youtube` at sort order 100, before Generic Web
at 10000. Bootstrap registers `YouTubeAdapter` before `GenericWebAdapter` and
registers `YtDlpFetchBackend` as `yt_dlp`. All registries are frozen afterward.

The adapter accepts only the supported YouTube host and path forms, and normalizes
video and playlist identity without network access. A watch URL with `list=` is a
single video. An explicit `/playlist?list=` is a collection. Community Posts and
active live recording remain outside Phase 8.

`YtDlpRunner` is reusable subprocess infrastructure. YouTube URL meaning, action
mapping, and collection semantics remain in `YouTubeAdapter`. The runner uses the
installed pinned `yt-dlp`, ignores user config, bounds process output and temporary
disk use, and terminates its process tree on timeout or cancellation. Cookies are
read only from `YOUTUBE_COOKIES_FILE` in process settings.
