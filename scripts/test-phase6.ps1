$ErrorActionPreference = 'Stop'

if (-not (Get-Command ffprobe -ErrorAction SilentlyContinue)) {
    throw 'Phase 6 requires ffprobe in PATH.'
}
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    throw 'Phase 6 requires ffmpeg in PATH.'
}

$python = Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { $python = 'python' }

& $python -m alembic upgrade head
& $python -m pytest tests/test_phase6_release_contract.py
& $python -m ruff check .
& $python -m ruff format --check .
& $python -m pyright
