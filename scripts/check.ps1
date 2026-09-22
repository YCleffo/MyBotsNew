[CmdletBinding()]
param([switch]$WithGpu)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $Root
try {
    if ($WithGpu) {
        docker compose -f compose.yaml -f compose.gpu.yaml run --rm mybots-app python -m mybots.diagnostics
    } else {
        docker compose run --rm mybots-app python -m mybots.diagnostics
    }
    if ($LASTEXITCODE -ne 0) { throw "Diagnostics failed with code $LASTEXITCODE" }
}
finally { Pop-Location }
