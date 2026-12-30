[CmdletBinding()]
param([switch]$WithGpu)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $Root
try {
    $compose = @("compose")
    if ($WithGpu) {
        $services = @(docker compose config --services)
        if ($LASTEXITCODE -ne 0) { throw "Unable to resolve Docker Compose services." }
        $compose += @("-f", "compose.yaml")
        if ($services -contains "telegram-bot-api") { $compose += @("-f", "compose.telegram.yaml") }
        $compose += @("-f", "compose.gpu.yaml")
    }
    $running = & docker @compose ps --status running -q mybots-app
    if ($LASTEXITCODE -ne 0) { throw "Unable to check application status." }
    if ($running) {
        # The polling heartbeat is local to the running container.
        & docker @compose exec -T mybots-app python -m mybots.diagnostics
    } else {
        & docker @compose run --rm mybots-app python -m mybots.diagnostics
    }
    if ($LASTEXITCODE -ne 0) { throw "Diagnostics failed with code $LASTEXITCODE" }
}
finally { Pop-Location }
