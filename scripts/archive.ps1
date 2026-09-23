[CmdletBinding()]
param(
    [string]$OutputPath,
    [switch]$Force
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

Add-Type -AssemblyName System.IO.Compression.FileSystem

# Verify Git is available
$gitCmd = Get-Command git -ErrorAction SilentlyContinue
if (-not $gitCmd) {
    throw "Git executable not found in PATH. Cannot safely determine files to archive."
}

# Resolve repository root
$repoRoot = (git rev-parse --show-toplevel 2>$null)
if (-not $repoRoot -or -not (Test-Path $repoRoot)) {
    throw "Unable to resolve git repository root."
}
$repoRoot = [System.IO.Path]::GetFullPath($repoRoot)

# Determine output path
if (-not $OutputPath) {
    $timestamp = (Get-Date).ToString("yyyyMMdd-HHmmss")
    $OutputPath = Join-Path $repoRoot "MyBots-$timestamp.zip"
} else {
    if (-not [System.IO.Path]::IsPathRooted($OutputPath)) {
        $OutputPath = Join-Path $repoRoot $OutputPath
    }
}
$OutputPath = [System.IO.Path]::GetFullPath($OutputPath)

if ((Test-Path $OutputPath) -and -not $Force) {
    throw "Output file already exists at '$OutputPath'. Use -Force to overwrite."
}

Write-Host "Determining files to archive from git..." -ForegroundColor Cyan

Push-Location $repoRoot
$stagingDir = [System.IO.Path]::Combine([System.IO.Path]::GetTempPath(), "mybots-archive-" + [System.Guid]::NewGuid().ToString("N"))

try {
    $rawFiles = git ls-files --cached --others --exclude-standard
    if ($LASTEXITCODE -ne 0) {
        throw "git ls-files failed with exit code $LASTEXITCODE"
    }

    # Defensive deny patterns
    $denyRegex = '^(?:.*[/\\])?(?:\.env|\.env\..*|\.venv[/\\].*|\.git[/\\].*|.*[/\\]__pycache__[/\\].*|.*\.py[co]|.*\.egg-info[/\\].*|\.pytest_cache[/\\].*|\.ruff_cache[/\\].*|\.pyright[/\\].*|runtime[/\\].*|data[/\\].*|logs[/\\].*|storage[/\\].*|tmp[/\\].*|cookies.*\.txt|.*\.session|.*\.session-journal|.*\.zip)$'

    $filesToArchive = [System.Collections.Generic.List[string]]::new()

    foreach ($file in $rawFiles) {
        $normalized = $file.Trim().Replace('\', '/')
        if ([string]::IsNullOrWhiteSpace($normalized)) {
            continue
        }

        # Allow .env.example explicitly
        if ($normalized -eq ".env.example" -or $normalized.EndsWith("/.env.example")) {
            $filesToArchive.Add($normalized)
            continue
        }

        # Check deny-list
        if ($normalized -match $denyRegex) {
            Write-Verbose "Skipping denied path: $normalized"
            continue
        }

        # Exclude output archive if it falls in repo
        $fullPath = [System.IO.Path]::GetFullPath((Join-Path $repoRoot $normalized))
        if ($fullPath -eq $OutputPath) {
            continue
        }

        if (Test-Path $fullPath -PathType Leaf) {
            $filesToArchive.Add($normalized)
        }
    }

    Write-Host "Found $($filesToArchive.Count) files eligible for archive." -ForegroundColor Green
    if ($filesToArchive.Count -eq 0) {
        throw "No files found to archive."
    }

    # Stage files preserving structure
    New-Item -ItemType Directory -Path $stagingDir -Force | Out-Null
    $count = 0
    foreach ($relPath in $filesToArchive) {
        $sourcePath = Join-Path $repoRoot $relPath
        $targetPath = Join-Path $stagingDir $relPath
        $targetParent = [System.IO.Path]::GetDirectoryName($targetPath)
        if (-not (Test-Path $targetParent)) {
            New-Item -ItemType Directory -Path $targetParent -Force | Out-Null
        }
        Copy-Item -LiteralPath $sourcePath -Destination $targetPath -Force
        $count++
        if ($count % 50 -eq 0) {
            Write-Host "Staged $count / $($filesToArchive.Count) files..."
        }
    }

    if (Test-Path $OutputPath) {
        Remove-Item -LiteralPath $OutputPath -Force
    }

    $parentOutput = [System.IO.Path]::GetDirectoryName($OutputPath)
    if (-not (Test-Path $parentOutput)) {
        New-Item -ItemType Directory -Path $parentOutput -Force | Out-Null
    }

    Write-Host "Compressing archive to '$OutputPath'..." -ForegroundColor Cyan
    [System.IO.Compression.ZipFile]::CreateFromDirectory($stagingDir, $OutputPath, [System.IO.Compression.CompressionLevel]::Optimal, $false)

    Write-Host "Archive created successfully: $OutputPath ($((Get-Item $OutputPath).Length) bytes)" -ForegroundColor Green
}
finally {
    Pop-Location
    if (Test-Path $stagingDir) {
        Remove-Item -LiteralPath $stagingDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
