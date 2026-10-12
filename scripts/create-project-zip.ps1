[CmdletBinding()]
param(
    [string]$OutputPath,
    [switch]$Force
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem


# ============================================================
# Helpers
# ============================================================

function Format-ByteSize {
    param(
        [Parameter(Mandatory = $true)]
        [long]$Bytes
    )

    if ($Bytes -ge 1GB) {
        return "{0:N2} GB" -f ($Bytes / 1GB)
    }

    if ($Bytes -ge 1MB) {
        return "{0:N2} MB" -f ($Bytes / 1MB)
    }

    if ($Bytes -ge 1KB) {
        return "{0:N2} KB" -f ($Bytes / 1KB)
    }

    return "$Bytes B"
}


# ============================================================
# Check Git
# ============================================================

$git = Get-Command git -CommandType Application -ErrorAction SilentlyContinue

if (-not $git) {
    throw @"
Git was not found in PATH.

Check:

    git --version
"@
}


# ============================================================
# Locate repository
# ============================================================

$startDirectory = if ($PSScriptRoot) {
    $PSScriptRoot
}
else {
    (Get-Location).Path
}

Write-Host ""
Write-Host "Resolving Git repository..." -ForegroundColor Cyan

$repoRoot = & git -C $startDirectory rev-parse --show-toplevel 2>$null

if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($repoRoot)) {
    throw "Unable to locate Git repository."
}

$repoRoot = [IO.Path]::GetFullPath($repoRoot.Trim())

if (-not (Test-Path -LiteralPath $repoRoot -PathType Container)) {
    throw "Repository does not exist: $repoRoot"
}

$projectName = Split-Path $repoRoot -Leaf


# ============================================================
# Resolve output archive
# ============================================================

if ([string]::IsNullOrWhiteSpace($OutputPath)) {
    $timestamp = Get-Date -Format "yyyyMMdd-HHmmss"

    $OutputPath = Join-Path `
        $repoRoot `
        "$projectName-$timestamp.zip"
}
elseif (-not [IO.Path]::IsPathRooted($OutputPath)) {
    $OutputPath = Join-Path $repoRoot $OutputPath
}

$archivePath = [IO.Path]::GetFullPath($OutputPath)

$archiveDirectory = [IO.Path]::GetDirectoryName($archivePath)

if (-not (Test-Path -LiteralPath $archiveDirectory)) {
    New-Item `
        -ItemType Directory `
        -Path $archiveDirectory `
        -Force |
    Out-Null
}

if (Test-Path -LiteralPath $archivePath) {
    if (-not $Force) {
        throw @"
Archive already exists:

    $archivePath

Use -Force to overwrite it.
"@
    }

    Remove-Item `
        -LiteralPath $archivePath `
        -Force
}


# ============================================================
# Read files from Git
#
# Git itself applies:
#
#   .gitignore
#   nested .gitignore
#   .git/info/exclude
#   global Git excludes
#
# --cached
#     tracked files
#
# --others
#     untracked files
#
# --exclude-standard
#     apply normal Git ignore rules
# ============================================================

Write-Host ""
Write-Host "Repository: $repoRoot"
Write-Host ""
Write-Host "Reading files using Git ignore rules..." `
    -ForegroundColor Cyan

Push-Location $repoRoot

try {
    $relativePaths = @(
        & git `
            -c core.quotePath=false `
            ls-files `
            --cached `
            --others `
            --exclude-standard
    )

    if ($LASTEXITCODE -ne 0) {
        throw "git ls-files failed with exit code $LASTEXITCODE."
    }
}
finally {
    Pop-Location
}


if ($relativePaths.Count -eq 0) {
    throw "Git returned no files to archive."
}


# ============================================================
# Validate physical files
# ============================================================

$files = [System.Collections.Generic.List[object]]::new()

$totalCandidates = $relativePaths.Count
$currentCandidate = 0

$rootPrefix = $repoRoot.TrimEnd(
    [IO.Path]::DirectorySeparatorChar,
    [IO.Path]::AltDirectorySeparatorChar
) + [IO.Path]::DirectorySeparatorChar


foreach ($relativePathRaw in $relativePaths) {

    $currentCandidate++

    if ([string]::IsNullOrWhiteSpace($relativePathRaw)) {
        continue
    }

    $relativePath = $relativePathRaw.Trim()
    $archiveRelativePath = $relativePath.Replace('\', '/')

    # Git can list already tracked files even when .gitignore excludes them.
    # Keep operator runtime material out of every source archive explicitly.
    if ($archiveRelativePath -match '^(runtime|data)/' -or
        ($archiveRelativePath -match '(^|/)\.env($|\.)' -and
         $archiveRelativePath -notmatch '(^|/)\.env\.example$')) {
        continue
    }

    $nativeRelativePath = $relativePath.Replace(
        '/',
        [IO.Path]::DirectorySeparatorChar
    )

    $fullPath = [IO.Path]::GetFullPath(
        (Join-Path $repoRoot $nativeRelativePath)
    )


    # --------------------------------------------------------
    # Security: path must remain inside repository
    # --------------------------------------------------------

    if (-not $fullPath.StartsWith(
            $rootPrefix,
            [StringComparison]::OrdinalIgnoreCase
        )) {
        throw "Unsafe path returned by Git: $relativePath"
    }


    # --------------------------------------------------------
    # Never add archive currently being created
    # --------------------------------------------------------

    if ($fullPath.Equals(
            $archivePath,
            [StringComparison]::OrdinalIgnoreCase
        )) {
        continue
    }


    # --------------------------------------------------------
    # A tracked file may currently be deleted from worktree
    # --------------------------------------------------------

    if (-not (
            Test-Path `
                -LiteralPath $fullPath `
                -PathType Leaf
        )) {
        continue
    }


    $fileInfo = Get-Item `
        -LiteralPath $fullPath `
        -Force

    if (($fileInfo.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw "Source archive refuses symlink: $relativePath"
    }


    $files.Add(
        [PSCustomObject]@{
            FullName     = $fileInfo.FullName
            RelativePath = $relativePath
            Length       = [long]$fileInfo.Length
        }
    )


    $percent = [math]::Round(
        ($currentCandidate / $totalCandidates) * 100
    )

    Write-Progress `
        -Id 1 `
        -Activity "Scanning project files" `
        -Status "$currentCandidate / $totalCandidates" `
        -CurrentOperation $relativePath `
        -PercentComplete $percent
}


Write-Progress `
    -Id 1 `
    -Activity "Scanning project files" `
    -Completed


if ($files.Count -eq 0) {
    throw "No physical files found to archive."
}


# ============================================================
# Calculate source size
# ============================================================

[long]$totalBytes = 0

foreach ($file in $files) {
    $totalBytes += $file.Length
}


Write-Host ""
Write-Host "Files selected by Git: $($files.Count)" `
    -ForegroundColor Green

Write-Host "Source size: $(Format-ByteSize $totalBytes)"
Write-Host ""


# ============================================================
# Create ZIP directly
#
# No staging directory required.
# ============================================================

Write-Host "Creating archive..." -ForegroundColor Cyan

$stopwatch = [Diagnostics.Stopwatch]::StartNew()

$stream = $null
$archive = $null

try {

    $stream = [IO.File]::Open(
        $archivePath,
        [IO.FileMode]::CreateNew,
        [IO.FileAccess]::Write,
        [IO.FileShare]::None
    )

    $archive = New-Object System.IO.Compression.ZipArchive(
        $stream,
        [IO.Compression.ZipArchiveMode]::Create,
        $false
    )


    $index = 0
    [long]$processedBytes = 0

    foreach ($file in $files) {

        $index++

        $zipPath = $file.RelativePath.Replace('\', '/')


        if ($totalBytes -gt 0) {

            $percent = [math]::Min(
                100,
                [math]::Round(
                    ($processedBytes / $totalBytes) * 100
                )
            )

        }
        else {

            $percent = [math]::Min(
                100,
                [math]::Round(
                    ($index / $files.Count) * 100
                )
            )

        }


        Write-Progress `
            -Id 1 `
            -Activity "Creating $projectName archive" `
            -Status (
            "$index / $($files.Count) files | " +
            "$(Format-ByteSize $processedBytes) / " +
            "$(Format-ByteSize $totalBytes)"
        ) `
            -CurrentOperation $file.RelativePath `
            -PercentComplete $percent


        [IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
            $archive,
            $file.FullName,
            $zipPath,
            [IO.Compression.CompressionLevel]::Optimal
        ) | Out-Null


        $processedBytes += $file.Length
    }
}
catch {

    if ($archive) {
        $archive.Dispose()
        $archive = $null
    }

    if ($stream) {
        $stream.Dispose()
        $stream = $null
    }

    if (Test-Path -LiteralPath $archivePath) {
        Remove-Item `
            -LiteralPath $archivePath `
            -Force `
            -ErrorAction SilentlyContinue
    }

    throw
}
finally {

    if ($archive) {
        $archive.Dispose()
    }

    if ($stream) {
        $stream.Dispose()
    }

    Write-Progress `
        -Id 1 `
        -Activity "Creating archive" `
        -Completed
}


$stopwatch.Stop()


# ============================================================
# Verify ZIP
# ============================================================

if (-not (
        Test-Path `
            -LiteralPath $archivePath `
            -PathType Leaf
    )) {
    throw "Archive was not created."
}


$archiveInfo = Get-Item -LiteralPath $archivePath

if ($archiveInfo.Length -eq 0) {
    throw "Created archive is empty."
}


$verificationArchive = [IO.Compression.ZipFile]::OpenRead(
    $archivePath
)

try {
    $archiveEntryCount = $verificationArchive.Entries.Count
}
finally {
    $verificationArchive.Dispose()
}


if ($archiveEntryCount -ne $files.Count) {
    throw @"
Archive verification failed.

Expected entries: $($files.Count)
Actual entries:   $archiveEntryCount
"@
}


# ============================================================
# Result
# ============================================================

Write-Host ""
Write-Host "============================================" `
    -ForegroundColor DarkGray

Write-Host "Archive created successfully!" `
    -ForegroundColor Green

Write-Host "============================================" `
    -ForegroundColor DarkGray

Write-Host ""

Write-Host "Project: $projectName"
Write-Host "Path:    $archivePath"
Write-Host "Files:   $archiveEntryCount"
Write-Host "Size:    $(Format-ByteSize $archiveInfo.Length)"
Write-Host "Time:    $([math]::Round($stopwatch.Elapsed.TotalSeconds, 1)) sec"

Write-Host ""

Write-Host "File selection:" -ForegroundColor Cyan
Write-Host "  git ls-files --cached --others --exclude-standard"

Write-Host ""

Write-Host "Ignore rules are taken automatically from:" `
    -ForegroundColor Cyan

Write-Host "  .gitignore"
Write-Host "  nested .gitignore files"
Write-Host "  .git/info/exclude"
Write-Host "  global Git excludes"

Write-Host ""

Write-Host "Archive verified successfully." `
    -ForegroundColor Green

Write-Host ""
