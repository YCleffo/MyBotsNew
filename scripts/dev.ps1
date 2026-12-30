[CmdletBinding()]
param(
    [switch]$WithGpu,
    [switch]$StartTelegramApi
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$EnvPath = Join-Path $Root ".env"

if (-not (Test-Path -LiteralPath $EnvPath)) {
    & (Join-Path $PSScriptRoot "init.ps1")
}

function Import-DotEnv([string]$Path) {
    foreach ($line in Get-Content -LiteralPath $Path) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith("#")) { continue }

        $parts = $trimmed -split "=", 2
        if ($parts.Count -ne 2) { continue }

        $name = $parts[0].Trim()
        $value = $parts[1].Trim()

        if (
            ($value.StartsWith('"') -and $value.EndsWith('"')) -or
            ($value.StartsWith("'") -and $value.EndsWith("'"))
        ) {
            $value = $value.Substring(1, $value.Length - 2)
        }

        [Environment]::SetEnvironmentVariable($name, $value, "Process")
    }
}

function Resolve-TelegramBotApiExecutable([string]$ConfiguredPath) {
    if ([string]::IsNullOrWhiteSpace($ConfiguredPath)) {
        throw "TELEGRAM_BOT_API_EXECUTABLE is empty"
    }

    $candidate = $ConfiguredPath.Trim()
    if (Test-Path -LiteralPath $candidate -PathType Leaf) {
        return (Resolve-Path -LiteralPath $candidate).Path
    }

    # Common Windows CMake/MSBuild layout: build\\Release\\telegram-bot-api.exe
    $parent = Split-Path -Parent $candidate
    $leaf = Split-Path -Leaf $candidate
    if ((Split-Path -Leaf $parent) -ieq "build" -and $leaf -ieq "telegram-bot-api.exe") {
        $releaseCandidate = Join-Path (Join-Path $parent "Release") $leaf
        if (Test-Path -LiteralPath $releaseCandidate -PathType Leaf) {
            Write-Host "Configured Telegram Bot API path was not found; using detected Release build:"
            Write-Host "  $releaseCandidate"
            return (Resolve-Path -LiteralPath $releaseCandidate).Path
        }
    }

    throw "telegram-bot-api.exe not found: $candidate"
}

Import-DotEnv $EnvPath

$services = @(docker compose --project-directory $Root config --services)
if ($LASTEXITCODE -ne 0) { throw "Unable to resolve Docker Compose services." }
$containerApi = $services -contains "telegram-bot-api"
if ($containerApi -and $StartTelegramApi) {
    throw "The Compose Bot API is enabled. Omit -StartTelegramApi to avoid a second server."
}

$telegramProcess = $null
$autoStart = $env:TELEGRAM_BOT_API_AUTOSTART -eq "true"

if (-not $containerApi -and ($StartTelegramApi -or $autoStart)) {
    $telegramExecutable = Resolve-TelegramBotApiExecutable $env:TELEGRAM_BOT_API_EXECUTABLE

    if ([string]::IsNullOrWhiteSpace($env:TELEGRAM_API_ID) -or [string]::IsNullOrWhiteSpace($env:TELEGRAM_API_HASH)) {
        throw "TELEGRAM_API_ID and TELEGRAM_API_HASH are required to start telegram-bot-api.exe"
    }

    $port = if ($env:TELEGRAM_BOT_API_HTTP_PORT) { [int]$env:TELEGRAM_BOT_API_HTTP_PORT } else { 8081 }
    $alreadyListening = Test-NetConnection -ComputerName "127.0.0.1" -Port $port -InformationLevel Quiet -WarningAction SilentlyContinue

    if ($alreadyListening) {
        Write-Host "telegram-bot-api already appears to be listening on port $port; not starting another process."
    } else {
        $dataDir = if ($env:TELEGRAM_BOT_API_DATA_DIR) { $env:TELEGRAM_BOT_API_DATA_DIR } else { ".\runtime\telegram-bot-api" }
        $tempDir = if ($env:TELEGRAM_BOT_API_TEMP_DIR) { $env:TELEGRAM_BOT_API_TEMP_DIR } else { ".\runtime\telegram-bot-api-temp" }

        if (-not [IO.Path]::IsPathRooted($dataDir)) { $dataDir = Join-Path $Root $dataDir }
        if (-not [IO.Path]::IsPathRooted($tempDir)) { $tempDir = Join-Path $Root $tempDir }

        New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
        New-Item -ItemType Directory -Force -Path $tempDir | Out-Null

        $telegramArgs = @(
            "--local",
            "--http-port=$port",
            "--dir=$dataDir",
            "--temp-dir=$tempDir"
        )

        Write-Host "Telegram Bot API executable: $telegramExecutable"
        Write-Host "Starting external telegram-bot-api.exe on port $port..."

        $telegramProcess = Start-Process `
            -FilePath $telegramExecutable `
            -ArgumentList $telegramArgs `
            -PassThru `
            -NoNewWindow
    }
}

Push-Location $Root
try {
    $compose = @("compose")
    if ($WithGpu) {
        $compose += @("-f", "compose.yaml")
        if ($containerApi) { $compose += @("-f", "compose.telegram.yaml") }
        $compose += @("-f", "compose.gpu.yaml")
        if (($env:COMPOSE_FILE -split ";") -contains "compose.telegram-only.yaml") {
            $compose += @("-f", "compose.telegram-only.yaml")
        }
    }
    $compose += @("up", "--build", "--remove-orphans")

    & docker @compose
    if ($LASTEXITCODE -ne 0) {
        throw "docker compose exited with code $LASTEXITCODE"
    }
}
finally {
    Pop-Location

    if ($null -ne $telegramProcess -and -not $telegramProcess.HasExited) {
        Write-Host "Stopping telegram-bot-api child process..."
        Stop-Process -Id $telegramProcess.Id -ErrorAction SilentlyContinue
    }
}
