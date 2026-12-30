# Project Roadmap

The deployed version must be checked separately. The repository already contains
the HTTP API, Vue 3 Mini App and workspace features through migration `0021_miniapp`.
See [the MYBOTS_22 verification report](MYBOTS_22.md) for tested scenarios and remaining work.

---

## 1. Foundation
- Generic source access layer: anonymous-first, cookie pools, profile health durability, rotation, and resolve-to-fetch affinity.
- Result presentation engine with dynamic source labeling and interactive Telegram actions ("Описание", "Аудио").
- Durable jobs engine with resource class isolation, atomic deduplication, and anti-stampede concurrency locking.
- Durable per-asset collection acquisition jobs with per-asset retry and a shared size budget.
- Zero forbidden type suppressions, strict Pyright typing, and consolidated release gate.

---

## 2. Source Adapters
- Independent source adapters implementing the declarative source protocol.
- Integration of specialized platform extractors and API clients utilizing the generic cookie pool and failure classifier.
- Architecture allows arbitrary new platforms without modifying generic core, Telegram routers, or delivery reconcilers.

---

## 3. HTTP API
- OpenAPI-compliant REST endpoints for initiating download requests, querying job progress, and retrieving media assets.
- WebApp session authentication with Telegram `initData` signature validation and role-based permissions.

---

## 4. Vue 3 Mini App
- Single-page application built with Vue.js.
- Responsive media gallery, asset streaming preview, user download history, and administration of users, access and maintenance mode.

---

## 5. Future Media Capabilities
- Multi-track audio and subtitle muxing.
- HLS/DASH adaptive bitrate transcoding pipelines.
- Distributed worker clustering across multiple nodes.
