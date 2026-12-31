#Requires -Version 5.1
<#
.SYNOPSIS
Журнал MyBots в цвете. По умолчанию читает Docker до нажатия Ctrl+C.
.EXAMPLE
.\scripts\logs.ps1 -Kind errors -Tail 300
.EXAMPLE
.\scripts\logs.ps1 -Path .\data\logs\downloads.log -Once -NoColor
#>
[CmdletBinding()]
param(
    [ValidateSet('all', 'downloads', 'commands', 'errors')]
    [string]$Kind = 'all',
    [ValidateRange(0, 100000)]
    [int]$Tail = 200,
    [switch]$Once,
    [switch]$NoColor,
    [switch]$Color,
    [string]$Path
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($Color -and $NoColor) { throw 'Укажите только один из параметров -Color и -NoColor.' }
$plain = $NoColor -or ([bool]$env:NO_COLOR -and -not $Color)

function Write-MyBotsActivity([string]$Line) {
    # Accept only activity records. Never interpret control sequences from a file.
    $Line = $Line -replace '[\x00-\x1f\x7f-\x9f]', ''
    if ($Line -notmatch '^\[(downloads|commands|errors)\] (.+)$') { return }
    $category = $Matches[1]
    if ($Kind -ne 'all' -and $Kind -ne $category) { return }
    if ($plain) {
        Write-Output $Line
        return
    }

    $fields = $Matches[2] -split ' \| '
    $tagColor = switch ($category) {
        'commands' { 'Magenta' }
        'errors'   { 'Red' }
        default    { 'Cyan' }
    }
    Write-Host "[$category] " -ForegroundColor $tagColor -NoNewline
    for ($i = 0; $i -lt $fields.Length; $i++) {
        if ($i) { Write-Host ' | ' -ForegroundColor DarkGray -NoNewline }
        $field = $fields[$i]
        if ($field -match '^(Источник(?: \(сайт\))? → )(https://\S+)$') {
            Write-Host $Matches[1] -ForegroundColor Yellow -NoNewline
            Write-Host $Matches[2] -ForegroundColor Cyan -NoNewline
            continue
        }
        $color = switch ($i) {
            0 { 'DarkGray' }
            1 { 'Yellow' }
            2 { 'Cyan' }
            3 { 'Magenta' }
            4 {
                switch ($field) {
                    'отправлено' { 'Green' }
                    'обработано' { 'Green' }
                    'ошибка'     { 'Red' }
                    default      { 'Yellow' }
                }
            }
            default {
                if ($category -eq 'errors') { 'Red' }
                elseif ($field -match '^https://') { 'Cyan' }
                else { 'Gray' }
            }
        }
        Write-Host $field -ForegroundColor $color -NoNewline
    }
    Write-Host ''
}

if ($Path) {
    Get-Content -LiteralPath $Path -Encoding UTF8 -Tail $Tail -Wait:(-not $Once) |
        ForEach-Object { Write-MyBotsActivity $_ }
    return
}

$previousEncoding = [Console]::OutputEncoding
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $options = @('compose', 'logs', '--no-color', '--no-log-prefix', '--tail', "$Tail")
    if (-not $Once) { $options += '--follow' }
    if (-not $Once -and -not $plain) {
        Write-Host "MyBots · $Kind · ожидание событий · Ctrl+C для выхода" -ForegroundColor Gray
    }
    docker @options mybots-app | ForEach-Object { Write-MyBotsActivity $_ }
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось прочитать журнал Docker Compose.' }
}
finally {
    Pop-Location
    [Console]::OutputEncoding = $previousEncoding
}
