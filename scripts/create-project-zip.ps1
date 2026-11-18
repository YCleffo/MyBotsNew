[CmdletBinding()]
param(
    [string]$OutputPath,
    [string]$RepositoryPath,
    [switch]$Force,
    [ValidateSet('Fastest', 'Optimal')]
    [string]$Compression = 'Fastest',
    [switch]$IncludeIgnoredStats,
    [switch]$Full,
    [switch]$IncludeAssets
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$git = Get-Command git -CommandType Application -ErrorAction SilentlyContinue |
    Select-Object -First 1
if ($null -eq $git) {
    throw 'Git was not found in PATH.'
}

function Invoke-GitCapture {
    param([string]$WorkingDirectory, [string[]]$Arguments)

    # All arguments come from fixed option lists. Paths go in WorkingDirectory.
    $startInfo = [Diagnostics.ProcessStartInfo]::new()
    $startInfo.FileName = $git.Source
    $startInfo.Arguments = (@('--no-optional-locks') + $Arguments) -join ' '
    $startInfo.WorkingDirectory = $WorkingDirectory
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    $startInfo.StandardOutputEncoding = [Text.Encoding]::UTF8
    $startInfo.StandardErrorEncoding = [Text.Encoding]::UTF8

    $process = [Diagnostics.Process]::new()
    $process.StartInfo = $startInfo
    try {
        if (-not $process.Start()) {
            throw 'Failed to start Git.'
        }
        $stderr = $process.StandardError.ReadToEndAsync()
        $stdout = $process.StandardOutput.ReadToEnd()
        $process.WaitForExit()
        $message = $stderr.GetAwaiter().GetResult()
        if ($process.ExitCode -ne 0) {
            throw "Git exited with code $($process.ExitCode). $($message.Trim())"
        }
        return $stdout
    }
    finally {
        $process.Dispose()
    }
}

function Format-ByteSize {
    param([long]$Bytes)

    if ($Bytes -ge 1GB) { return '{0:N2} GB' -f ($Bytes / 1GB) }
    if ($Bytes -ge 1MB) { return '{0:N2} MB' -f ($Bytes / 1MB) }
    if ($Bytes -ge 1KB) { return '{0:N2} KB' -f ($Bytes / 1KB) }
    return "$Bytes B"
}

$assetCategories = [ordered]@{
    'Fonts' = @('.ttf', '.otf', '.woff', '.woff2', '.eot', '.pfb', '.pfm')
    'Images and SVG icons' = @(
        '.svg', '.png', '.jpg', '.jpeg', '.jfif', '.gif', '.webp',
        '.avif', '.bmp', '.ico', '.icns', '.tif', '.tiff', '.heic', '.psd'
    )
    'Audio and video' = @(
        '.mp3', '.ogg', '.oga', '.wav', '.flac', '.aac', '.m4a', '.opus',
        '.mp4', '.m4v', '.webm', '.mov', '.avi', '.mkv', '.wmv'
    )
    'Archives and binaries' = @(
        '.zip', '.rar', '.7z', '.tar', '.gz', '.bz2', '.xz',
        '.exe', '.dll', '.so', '.dylib', '.pdb', '.obj', '.o',
        '.bin', '.apk', '.aab', '.jar', '.class', '.pyc', '.wasm'
    )
}
$generatedDirectories = '(^|/)(node_modules|vendor|build|dist|coverage|\.next|\.nuxt|\.turbo|\.cache|\.venv|__pycache__|\.pytest_cache|\.ruff_cache|playwright-report|test-results)(/|$)'

function Get-ArchiveSkipReason {
    param([string]$RelativePath)

    # Tracked files can bypass Git's ignore rules.
    if ($RelativePath -match '^(runtime|data)/' -or
        ($RelativePath -match '(^|/)\.env($|\.)' -and
         $RelativePath -notmatch '(^|/)\.env\.example$') -or
        $RelativePath -match '(^|/)(cookies[^/]*\.txt|[^/]*\.session(-journal)?)$') {
        return 'Operator files'
    }
    if ($IncludeAssets) { return }
    if ($RelativePath -match $generatedDirectories) {
        return 'Generated and dependency directories'
    }

    $extension = [IO.Path]::GetExtension($RelativePath)
    foreach ($category in $assetCategories.Keys) {
        if ($assetCategories[$category] -contains $extension) {
            return $category
        }
    }
}

if ([string]::IsNullOrWhiteSpace($RepositoryPath)) {
    $RepositoryPath = Join-Path $PSScriptRoot '..'
}
$candidateRoot = (Resolve-Path -LiteralPath $RepositoryPath).Path
$gitRoot = Invoke-GitCapture $candidateRoot @('rev-parse', '--show-toplevel')
$root = [IO.Path]::GetFullPath($gitRoot.TrimEnd([char]13, [char]10))
$projectName = Split-Path $root -Leaf

if ([string]::IsNullOrWhiteSpace($OutputPath)) {
    $OutputPath = "$projectName-$(Get-Date -Format 'yyyyMMdd-HHmmss').zip"
}
if (-not [IO.Path]::IsPathRooted($OutputPath)) {
    $OutputPath = Join-Path $root $OutputPath
}
$archivePath = [IO.Path]::GetFullPath($OutputPath)
$archiveDirectory = [IO.Path]::GetDirectoryName($archivePath)
if (Test-Path -LiteralPath $archivePath) {
    if (-not (Test-Path -LiteralPath $archivePath -PathType Leaf)) {
        throw "Archive output is not a file at $archivePath"
    }
    if (-not $Force) {
        throw "Archive already exists at $archivePath. Use -Force to replace it."
    }
}

Write-Host "Repository $root"
$mode = 'Current Git changes'
$relativePaths = [Collections.Generic.List[string]]::new()
$status = @()
if (-not $Full) {
    $status = (Invoke-GitCapture $root @(
        'status', '--porcelain=v1', '-z', '--untracked-files=all'
    )).Split([char[]]@([char]0), [StringSplitOptions]::RemoveEmptyEntries)
    for ($index = 0; $index -lt $status.Count; $index++) {
        $record = $status[$index]
        if ($record.Length -lt 4 -or $record[2] -ne ' ') {
            throw 'Git returned an invalid porcelain record.'
        }
        $state = $record.Substring(0, 2)
        $path = $record.Substring(3)
        if ($state -match '[RC]') {
            $index++
            if ($index -ge $status.Count) {
                throw 'Git returned an incomplete rename or copy record.'
            }
        }
        if ($state.Contains('D')) {
            Write-Host "Deleted path skipped $path" -ForegroundColor DarkYellow
        }
        else {
            $relativePaths.Add($path)
        }
    }
}

if ($Full -or $status.Count -eq 0) {
    $mode = if ($Full) { 'Full Git-visible project' } else { 'Full Git-visible project (clean worktree)' }
    $listing = Invoke-GitCapture $root @('ls-files', '--cached', '--others', '--exclude-standard', '-z')
    $relativePaths.AddRange($listing.Split([char[]]@([char]0), [StringSplitOptions]::RemoveEmptyEntries))
}
Write-Host "Selection $mode" -ForegroundColor Cyan

$separator = [IO.Path]::DirectorySeparatorChar
$comparison = if ($separator -eq '\') { [StringComparison]::OrdinalIgnoreCase } else { [StringComparison]::Ordinal }
$rootPrefix = $root.TrimEnd($separator, [IO.Path]::AltDirectorySeparatorChar) + $separator
$seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
$checkedDirectories = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
$files = [Collections.Generic.List[object]]::new()
$excluded = @{}
[long]$totalBytes = 0
foreach ($path in $relativePaths) {
    if (-not $seen.Add($path)) { continue }

    $fullPath = [IO.Path]::GetFullPath((Join-Path $root $path.Replace('/', $separator)))
    if ($path.Contains('\') -or -not $fullPath.StartsWith($rootPrefix, $comparison)) {
        throw "Unsafe path returned by Git: $path"
    }
    if ($fullPath.Equals($archivePath, $comparison) -or
        $path -match '(^|/)\.mybots-archive-[0-9a-f]{32}\.tmp$') { continue }

    $reason = Get-ArchiveSkipReason $path
    if ($reason) {
        $excluded[$reason] = 1 + $excluded[$reason]
        continue
    }
    if (-not (Test-Path -LiteralPath $fullPath -PathType Leaf)) { continue }

    $file = Get-Item -LiteralPath $fullPath -Force
    if ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "Source archive refuses symlink: $path"
    }
    $directory = $file.Directory
    while ($directory.FullName.StartsWith($rootPrefix, $comparison) -and
           $checkedDirectories.Add($directory.FullName)) {
        if ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Source archive refuses symlinked directory: $path"
        }
        $directory = $directory.Parent
    }

    # Netscape profiles may use arbitrary names outside the default cookie root.
    $probe = [byte[]]::new(256)
    $stream = [IO.File]::OpenRead($file.FullName)
    try {
        $read = $stream.Read($probe, 0, $probe.Length)
        $header = [Text.Encoding]::ASCII.GetString($probe, 0, $read)
    }
    finally {
        $stream.Dispose()
    }
    if ($header -match '(?m)^# (Netscape )?HTTP Cookie File') {
        $excluded['Cookie material'] = 1 + $excluded['Cookie material']
        continue
    }

    $files.Add([PSCustomObject]@{ File = $file; RelativePath = $path })
    $totalBytes += $file.Length
}

if ($files.Count -eq 0) {
    Write-Host 'No files selected. Nothing to archive.' -ForegroundColor Yellow
    return
}

Write-Host "Files $($files.Count) | Source size $(Format-ByteSize $totalBytes)"
Write-Host "Assets included $([bool]$IncludeAssets)"
foreach ($category in ($excluded.Keys | Sort-Object)) {
    Write-Host "Excluded $($excluded[$category]) from $category"
}

if ($IncludeIgnoredStats) {
    try {
        $ignored = Invoke-GitCapture $root @('ls-files', '--others', '--ignored', '--exclude-standard', '-z')
        Write-Host "Ignored by Git $($ignored.Split([char[]]@([char]0), [StringSplitOptions]::RemoveEmptyEntries).Count) files"
    }
    catch {
        Write-Host 'Ignored-file statistics unavailable.' -ForegroundColor DarkYellow
    }
}

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$level = [IO.Compression.CompressionLevel]$Compression
[void][IO.Directory]::CreateDirectory($archiveDirectory)
$tempPath = Join-Path $archiveDirectory ('.mybots-archive-' + [guid]::NewGuid().ToString('N') + '.tmp')
$stopwatch = [Diagnostics.Stopwatch]::StartNew()

try {
    $zip = [IO.Compression.ZipFile]::Open($tempPath, [IO.Compression.ZipArchiveMode]::Create)
    try {
        for ($index = 0; $index -lt $files.Count; $index++) {
            $entry = $files[$index]
            if ($index % 100 -eq 0 -or $index -eq $files.Count - 1) {
                Write-Progress -Activity "Creating $projectName archive" -Status "$($index + 1) / $($files.Count) files" -PercentComplete (100 * $index / $files.Count)
            }
            [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                $zip, $entry.File.FullName, $entry.RelativePath, $level
            )
        }
    }
    finally {
        $zip.Dispose()
    }

    $zip = [IO.Compression.ZipFile]::OpenRead($tempPath)
    try {
        if ($zip.Entries.Count -ne $files.Count) {
            throw "Archive verification failed. Expected $($files.Count) entries, found $($zip.Entries.Count)."
        }
    }
    finally {
        $zip.Dispose()
    }

    if ($Force -and [IO.File]::Exists($archivePath)) {
        [IO.File]::Replace($tempPath, $archivePath, [NullString]::Value)
    }
    else {
        [IO.File]::Move($tempPath, $archivePath)
    }
}
finally {
    [IO.File]::Delete($tempPath)
    Write-Progress -Activity "Creating $projectName archive" -Completed
}

$stopwatch.Stop()
$archiveInfo = Get-Item -LiteralPath $archivePath
Write-Host "Archive created and verified at $($archiveInfo.FullName)" -ForegroundColor Green
Write-Host "Files $($files.Count) | Size $(Format-ByteSize $archiveInfo.Length) | Compression $Compression | Time $([math]::Round($stopwatch.Elapsed.TotalSeconds, 1)) sec"
