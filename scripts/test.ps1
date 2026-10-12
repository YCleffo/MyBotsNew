<# Canonical MyBots offline release gate. -Fast is a developer-only subset. #>
[CmdletBinding()]
param([switch]$Fast, [switch]$Live, [switch]$TelegramLive)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$LocalPython = Join-Path $Root '.venv/Scripts/python.exe'
$Python = if (Test-Path -LiteralPath $LocalPython) { $LocalPython } else { (Get-Command python -ErrorAction Stop).Source }
if ($TelegramLive -and -not $Live) { throw '-TelegramLive requires -Live.' }

$Arguments = @('scripts/release_gate.py')
if ($Fast) { $Arguments += '--fast' }
if ($Live) { $Arguments += '--live' }
if ($TelegramLive) { $Arguments += '--telegram-live' }

Push-Location $Root
try {
    & $Python @Arguments
    if ($LASTEXITCODE -ne 0) { throw "MyBots release gate failed with exit code $LASTEXITCODE" }
} finally {
    Pop-Location
}
