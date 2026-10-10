param(
    [switch]$Live,
    [switch]$TelegramLive
)

$ErrorActionPreference = "Stop"

$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$python = Join-Path $root ".venv\Scripts\python.exe"
$ruff = Join-Path $root ".venv\Scripts\ruff.exe"
$pyright = Join-Path $root ".venv\Scripts\pyright.exe"
$alembic = Join-Path $root ".venv\Scripts\alembic.exe"

foreach ($tool in @($python, $ruff, $pyright, $alembic)) {
    if (-not (Test-Path -LiteralPath $tool)) { throw "Required release tool missing: $tool" }
}
foreach ($tool in @("ffmpeg", "ffprobe", "node", "git")) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "Required release prerequisite missing from PATH: $tool"
    }
}
if (-not $env:MYBOTS_TEST_DATABASE_URL) {
    throw "MYBOTS_TEST_DATABASE_URL is required for the disposable release database."
}
if ($TelegramLive -and -not $Live) { throw "-TelegramLive requires -Live." }
if ($Live) {
    if (-not $env:MYBOTS_YOUTUBE_LIVE_TEST_URL) {
        throw "MYBOTS_YOUTUBE_LIVE_TEST_URL is required for -Live."
    }
    if (-not $env:MYBOTS_LIVE_TEST_DATABASE_URL) {
        throw "MYBOTS_LIVE_TEST_DATABASE_URL is required for a separate disposable live database."
    }
    if ($env:MYBOTS_LIVE_TEST_DATABASE_URL -eq $env:MYBOTS_TEST_DATABASE_URL) {
        throw "Live and frozen test databases must differ."
    }
}
if ($TelegramLive -and -not $env:MYBOTS_TELEGRAM_LIVE_CHAT_ID) {
    throw "MYBOTS_TELEGRAM_LIVE_CHAT_ID is required for -TelegramLive."
}

function Invoke-Gate {
    param([string]$Name, [string]$Executable, [string[]]$Arguments)
    Write-Host "Release gate: $Name"
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Name failed with exit code $LASTEXITCODE" }
}

Push-Location $root
try {
    Invoke-Gate "yt-dlp installed version" $python @("-m", "yt_dlp", "--version")
    Invoke-Gate "Alembic upgrade head" $alembic @("upgrade", "head")
    Invoke-Gate "Complete mandatory offline suite" $python @(
        "-m", "pytest", "-q", "-m", "not live", "tests"
    )
    if ($Live) {
        $frozenDatabaseUrl = $env:MYBOTS_TEST_DATABASE_URL
        $oldMediaRoot = $env:MYBOTS_YOUTUBE_LIVE_MEDIA_ROOT
        try {
            $env:MYBOTS_TEST_DATABASE_URL = $env:MYBOTS_LIVE_TEST_DATABASE_URL
            $env:MYBOTS_YOUTUBE_LIVE_MEDIA_ROOT = Join-Path $env:TEMP "mybots-phase8-release-media"
            Invoke-Gate "Live database migration" $alembic @("upgrade", "head")
            Invoke-Gate "Real YouTube and PostgreSQL" $python @(
                "-m", "pytest", "-q", "-m", "live", "tests/live/test_youtube_live.py",
                "tests/live/test_youtube_durable_live.py", "tests/live/test_youtube_limits_live.py"
            )
            if ($TelegramLive) {
                Invoke-Gate "Real YouTube to Telegram" $python @(
                    "-m", "pytest", "-q", "tests/live/test_youtube_telegram_live.py"
                )
            }
        }
        finally {
            $env:MYBOTS_TEST_DATABASE_URL = $frozenDatabaseUrl
            $env:MYBOTS_YOUTUBE_LIVE_MEDIA_ROOT = $oldMediaRoot
        }
    }
    Invoke-Gate "Ruff check" $ruff @("check", "src", "tests", "migrations")
    Invoke-Gate "Ruff format check" $ruff @("format", "--check", "src", "tests", "migrations")
    Invoke-Gate "Pyright" $pyright @()
    Invoke-Gate "Git diff check" "git" @("diff", "--check")
}
finally {
    Pop-Location
}
