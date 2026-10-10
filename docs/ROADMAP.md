# Project Roadmap

The development trajectory for MyBots is structured into sequential milestones:

---

## 1. Foundation (Current State — Complete)
- Generic source access layer: anonymous-first, cookie pools, profile health durability, rotation, and resolve-to-fetch affinity.
- Result presentation engine with dynamic source labeling and interactive Telegram actions ("Описание", "Аудио").
- Durable jobs engine with resource class isolation, atomic deduplication, and anti-stampede concurrency locking.
- Bounded parallel collection acquisition fan-out with per-asset retry and parent cancellation propagation.
- Zero forbidden type suppressions, strict Pyright typing, and consolidated release gate.

---

## 2. Additional Source Adapters
- Independent source adapters implementing the declarative source protocol.
- Integration of specialized platform extractors and API clients utilizing the generic cookie pool and failure classifier.
- Architecture allows arbitrary new platforms without modifying generic core, Telegram routers, or delivery reconcilers.

---

## 3. Public & Internal HTTP API
- OpenAPI-compliant REST endpoints for initiating download requests, querying job progress, and retrieving media assets.
- WebApp session authentication with Telegram `initData` signature validation and role-based permissions.

---

## 4. Modern Web Frontend
- Single-page application built with Vue.js.
- Responsive media gallery, asset streaming preview, user download history, and administrative dashboard for managing sources and cookie health.

---

## 5. Advanced Media Capabilities
- Multi-track audio and subtitle muxing.
- HLS/DASH adaptive bitrate transcoding pipelines.
- Distributed worker clustering across multiple nodes.
