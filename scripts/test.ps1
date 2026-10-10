[CmdletBinding()]
param()
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $Root
try {
    python -m ruff check .
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    python -m ruff format --check .
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    pyright
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    pytest -m "not live"
    exit $LASTEXITCODE
}
finally { Pop-Location }
