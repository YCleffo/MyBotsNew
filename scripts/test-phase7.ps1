$ErrorActionPreference = "Stop"

$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$python = Join-Path $root ".venv\Scripts\python.exe"
$ruff = Join-Path $root ".venv\Scripts\ruff.exe"
$pyright = Join-Path $root ".venv\Scripts\pyright.exe"
$alembic = Join-Path $root ".venv\Scripts\alembic.exe"

foreach ($tool in @($python, $ruff, $pyright, $alembic)) {
    if (-not (Test-Path -LiteralPath $tool)) { throw "Required release tool missing: $tool" }
}
foreach ($tool in @("ffmpeg", "ffprobe", "git")) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "Required release prerequisite missing from PATH: $tool"
    }
}
if (-not $env:MYBOTS_TEST_DATABASE_URL) {
    throw "MYBOTS_TEST_DATABASE_URL is required for the disposable PostgreSQL release database."
}
if ($env:MYBOTS_TEST_DATABASE_URL -notmatch '^postgresql\+asyncpg://' -or
    $env:MYBOTS_TEST_DATABASE_URL -notmatch '/[^/?]*(test|release)[^/?]*(\?|$)') {
    throw "MYBOTS_TEST_DATABASE_URL must be an asyncpg URL naming a disposable test/release database."
}

function Invoke-ReleaseGate {
    param([string]$Name, [string]$Executable, [string[]]$Arguments)
    Write-Host "Release gate: $Name"
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Name failed with exit code $LASTEXITCODE" }
}

Push-Location $root
try {
    Invoke-ReleaseGate "Alembic upgrade head" $alembic @("upgrade", "head")
    Invoke-ReleaseGate "Migration and schema tests" $python @(
        "-m", "pytest", "-q", "tests/test_migration_contract.py",
        "tests/integration/test_postgres_migration.py"
    )
    Invoke-ReleaseGate "Phase 6 integration and E2E" $python @(
        "-m", "pytest", "-q", "tests/test_phase6_release_contract.py",
        "tests/integration/test_phase6_e2e.py", "tests/integration/test_hardening_postgres.py"
    )
    Invoke-ReleaseGate "Phase 7 unit tests" $python @(
        "-m", "pytest", "-q", "tests/test_phase7_unit.py", "tests/test_safe_http_pinning.py"
    )
    Invoke-ReleaseGate "Phase 7 integration and E2E" $python @(
        "-m", "pytest", "-q", "tests/e2e/test_telegram_pipeline.py",
        "tests/integration/test_phase7_runtime_registry.py"
    )
    Invoke-ReleaseGate "Ruff check" $ruff @("check", "src", "tests", "migrations")
    Invoke-ReleaseGate "Ruff format check" $ruff @("format", "--check", "src", "tests", "migrations")
    Invoke-ReleaseGate "Pyright" $pyright @()
    Invoke-ReleaseGate "Git diff check" "git" @("diff", "--check")
}
finally {
    Pop-Location
}
