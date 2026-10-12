# Source Access pre-change audit (2026-10-11)

This records the working tree as found before implementation changes in this task. The tree already contained uncommitted edits; these findings describe that tree, not the last commit.

Migration audit correction: Git HEAD also contained the published `0017_asset_role` revision. It remains byte-for-byte unchanged; Source Access schema changes follow it in `0018_source_access_hardening`.

| Claim | Status | File and exact symbol/lines | Tests proving it |
|---|---|---|---|
| Typed presentation metadata | CONFIRMED | `src/mybots/core/presentation.py:73`, `metadata` and `_default_metadata` | `tests/test_presentation_unit.py`, Pyright strict: 0 errors |
| No stale text import | CONFIRMED | `src/mybots/core/text.py`, no `unicodedata` import | Ruff: all checks passed |
| Request status initialized | CONFIRMED | `src/mybots/downloads/service.py:310`, `new_req_status` | `tests/test_download_requests_unit.py`, Pyright strict: 0 errors |
| Source Access components exist | CONFIRMED | `src/mybots/sources/access/{material,pool,planner,repository,service}.py` | `tests/test_source_access_unit.py` |
| Production Source Access composition | PARTIAL | `src/mybots/bootstrap.py:96-161`, services supplied to YouTube and fetch backend; runtime DB path not yet exercised | Unit coverage only; no production composition access test |
| Single YouTube cookie setting removed | PARTIAL | `src/mybots/bootstrap.py:133` still passes `cookies_file=None` to runner | No regression test |
| 0015/0016 migration baseline | CONFIRMED | `migrations/versions/0015_source_auth_profiles.py`, `0016_telegram_action_tokens.py`; untracked `0017_source_access_hardening.py` | `tests/test_migration_contract.py` does not rehearse 0015/0016 upgrades |
| ResultPresentation delivery path | CONFIRMED | `src/mybots/delivery/reconciler.py:152` builds it | `tests/test_presentation_actions_unit.py` covers builder, not full delivery |
| Durable callback token | PARTIAL | `src/mybots/telegram/router.py:95-255`, DB token lookup; callback update marked processed before action | `tests/test_presentation_actions_unit.py` uses mocks |
| Audio handler registered | PARTIAL | `src/mybots/bootstrap.py:246-255`, untracked `src/mybots/media/derivation.py`; delivery is direct and has no retry-safe intent | No handler integration test |
| Network outside callback DB transaction | PARTIAL | `src/mybots/telegram/router.py:95-120`, separate session is used in production; callback marked processed before network action | No real DB/network boundary test |
| Durable collection fan-out | MISSING | `src/mybots/downloads/handler.py:181-314`, one `download` job loops over reservations | `tests/test_collection_fanout_unit.py` tests semaphore behavior only |
| Resource partitioning | PARTIAL | `src/mybots/bootstrap.py:259-294`, dedicated resource workers | `tests/integration/test_runtime_composition.py` does not exercise production latency under load |
| Atomic active-job dedupe | PARTIAL | `src/mybots/db/repositories/jobs.py:132-151`, transaction advisory lock before active-job SELECT | No two-session race test |
| Canonical full release gate | MISSING | `scripts/test.ps1`, `-Integration` and `-DockerBuild` opt in; `.github/workflows/ci.yml` duplicates commands | No gate parity test |

Baseline validation: offline unit tests 130 passed, 1 failed, 1 skipped; Ruff passed; Pyright strict 0 errors and 0 warnings. The failing test expects an obsolete audio dedupe key without the quality suffix.
