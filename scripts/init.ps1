[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$EnvPath = Join-Path $Root ".env"
$Example = Join-Path $Root ".env.example"

if (-not (Test-Path $EnvPath)) {
    Copy-Item $Example $EnvPath
    Write-Host "Created .env from .env.example"
} else {
    Write-Host ".env already exists; leaving it unchanged"
}

New-Item -ItemType Directory -Force -Path (Join-Path $Root "data\media") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $Root "data\tmp") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $Root "data\logs") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $Root "runtime") | Out-Null
Write-Host "Starter initialized. Review .env before starting."
