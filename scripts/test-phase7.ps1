$ErrorActionPreference = "Stop"
$python = Join-Path $PSScriptRoot "..\.venv\Scripts\python.exe"
$ruff = Join-Path $PSScriptRoot "..\.venv\Scripts\ruff.exe"
$pyright = Join-Path $PSScriptRoot "..\.venv\Scripts\pyright.exe"
$alembic = Join-Path $PSScriptRoot "..\.venv\Scripts\alembic.exe"
if (-not $env:MYBOTS_TEST_DATABASE_URL) {
    throw "MYBOTS_TEST_DATABASE_URL is required; Phase 7 integration/E2E tests must not be skipped."
}
& $alembic heads
& $python -m pytest -q
& $ruff check src tests migrations
& $ruff format --check src tests migrations
& $pyright
git diff --check
