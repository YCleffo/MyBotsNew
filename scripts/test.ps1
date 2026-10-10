<#
.SYNOPSIS
    MyBots release gate. Runs the full mandatory offline test suite plus
    optional integration/live gates.

.PARAMETER Integration
    Run tests that require MYBOTS_TEST_DATABASE_URL (a disposable PostgreSQL
    database). Implies Alembic migrations against that database.

.PARAMETER Live
    Run real YouTube network tests. Requires MYBOTS_YOUTUBE_LIVE_TEST_URL and
    MYBOTS_LIVE_TEST_DATABASE_URL (must differ from MYBOTS_TEST_DATABASE_URL).

.PARAMETER TelegramLive
    Run real Telegram delivery tests (requires -Live and
    MYBOTS_TELEGRAM_LIVE_CHAT_ID).

.EXAMPLE
    .\scripts\test.ps1
    # Full offline suite: unit tests + static analysis.

    .\scripts\test.ps1 -Integration
    # Offline suite + PostgreSQL integration / E2E tests.

    .\scripts\test.ps1 -Integration -Live
    # All of the above + real YouTube network tests.

    .\scripts\test.ps1 -Integration -Live -TelegramLive
    # All of the above + real Telegram delivery tests.
#>
[CmdletBinding()]
param(
    [switch]$Integration,
    [switch]$Live,
    [switch]$TelegramLive,
    [switch]$DockerBuild
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$Root     = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Python   = Join-Path $Root ".venv\Scripts\python.exe"
$Ruff     = Join-Path $Root ".venv\Scripts\ruff.exe"
$Pyright  = Join-Path $Root ".venv\Scripts\pyright.exe"
$Alembic  = Join-Path $Root ".venv\Scripts\alembic.exe"

# ── prerequisite checks ──────────────────────────────────────────────────────
foreach ($Tool in @($Python, $Ruff, $Pyright, $Alembic)) {
    if (-not (Test-Path -LiteralPath $Tool)) {
        throw "Required tool missing: $Tool (run scripts\init.ps1 first)"
    }
}
foreach ($Cmd in @("ffmpeg", "ffprobe", "git")) {
    if (-not (Get-Command $Cmd -ErrorAction SilentlyContinue)) {
        throw "Required prerequisite not in PATH: $Cmd"
    }
}
if ($TelegramLive -and -not $Live) {
    throw "-TelegramLive requires -Live."
}
if ($Integration) {
    if (-not $env:MYBOTS_TEST_DATABASE_URL) {
        throw "MYBOTS_TEST_DATABASE_URL is required for -Integration."
    }
}
if ($Live) {
    if (-not $Integration) {
        throw "-Live requires -Integration."
    }
    if (-not $env:MYBOTS_YOUTUBE_LIVE_TEST_URL) {
        throw "MYBOTS_YOUTUBE_LIVE_TEST_URL is required for -Live."
    }
    if (-not $env:MYBOTS_LIVE_TEST_DATABASE_URL) {
        throw "MYBOTS_LIVE_TEST_DATABASE_URL is required for -Live."
    }
    if ($env:MYBOTS_LIVE_TEST_DATABASE_URL -eq $env:MYBOTS_TEST_DATABASE_URL) {
        throw "Live and integration test databases must be different."
    }
}
if ($TelegramLive -and -not $env:MYBOTS_TELEGRAM_LIVE_CHAT_ID) {
    throw "MYBOTS_TELEGRAM_LIVE_CHAT_ID is required for -TelegramLive."
}

# ── helper ───────────────────────────────────────────────────────────────────
function Invoke-Gate {
    param([string]$Name, [string]$Executable, [string[]]$Arguments)
    Write-Host ""
    Write-Host "── $Name" -ForegroundColor Cyan
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Name FAILED (exit $LASTEXITCODE)" }
}

# ── run gates ────────────────────────────────────────────────────────────────
Push-Location $Root
try {
    # Always: check yt-dlp is installed
    Invoke-Gate "yt-dlp version" $Python @("-m", "yt_dlp", "--version")

    if ($Integration) {
        Invoke-Gate "Alembic upgrade head (integration DB)" $Alembic @("upgrade", "head")
        Invoke-Gate "Migration contract" $Python @(
            "-m", "pytest", "-q",
            "tests/test_migration_contract.py",
            "tests/integration/test_postgres_migration.py"
        )
    }

    # Mandatory offline unit suite (always runs)
    Invoke-Gate "Offline unit suite" $Python @(
        "-m", "pytest", "-q", "-m", "not live",
        "--ignore=tests/integration", "--ignore=tests/e2e", "--ignore=tests/live",
        "tests"
    )

    if ($Integration) {
        Invoke-Gate "Integration + E2E suite" $Python @(
            "-m", "pytest", "-q", "-m", "not live",
            "tests/integration", "tests/e2e"
        )
    }

    if ($Live) {
        $FrozenDb  = $env:MYBOTS_TEST_DATABASE_URL
        $OldMedia  = $env:MYBOTS_YOUTUBE_LIVE_MEDIA_ROOT
        try {
            $env:MYBOTS_TEST_DATABASE_URL        = $env:MYBOTS_LIVE_TEST_DATABASE_URL
            $env:MYBOTS_YOUTUBE_LIVE_MEDIA_ROOT  = Join-Path $env:TEMP "mybots-live-media"
            Invoke-Gate "Alembic upgrade head (live DB)" $Alembic @("upgrade", "head")
            Invoke-Gate "Live YouTube tests" $Python @(
                "-m", "pytest", "-q", "-m", "live",
                "tests/live/test_youtube_live.py",
                "tests/live/test_youtube_durable_live.py",
                "tests/live/test_youtube_limits_live.py"
            )
            if ($TelegramLive) {
                Invoke-Gate "Live Telegram delivery tests" $Python @(
                    "-m", "pytest", "-q",
                    "tests/live/test_youtube_telegram_live.py"
                )
            }
        } finally {
            $env:MYBOTS_TEST_DATABASE_URL       = $FrozenDb
            $env:MYBOTS_YOUTUBE_LIVE_MEDIA_ROOT = $OldMedia
        }
    }

    # Static analysis & hygiene (always)
    Invoke-Gate "Forbidden type suppressions check" $Python @("-c", "import sys, pathlib; py_files = list(pathlib.Path('src').rglob('*.py')) + list(pathlib.Path('tests').rglob('*.py')); bad = [str(f) for f in py_files if 'type: ignore' in f.read_text('utf-8') or 'pyright: ignore' in f.read_text('utf-8')]; (print(f'Forbidden type ignore found in: {bad}'), sys.exit(1)) if bad else None")
    Invoke-Gate "Secret cookie hygiene" $Python @("-c", "import subprocess, sys; res = subprocess.run(['git', 'ls-files', 'runtime/cookies'], capture_output=True, text=True); (print('Tracked cookie files found!'), sys.exit(1)) if res.stdout.strip() else None")
    Invoke-Gate "Ruff lint" $Ruff @("check", "src", "tests", "migrations")
    Invoke-Gate "Ruff format" $Ruff @("format", "--check", "src", "tests", "migrations")
    Invoke-Gate "Pyright" $Pyright @()
    Invoke-Gate "Git whitespace check" "git" @("diff", "--check")

    if ($DockerBuild) {
        Invoke-Gate "Docker build" "docker" @("build", "-t", "mybots:test", "-f", "Dockerfile", ".")
    }

    Write-Host ""
    Write-Host "All gates passed." -ForegroundColor Green
} finally {
    Pop-Location
}
