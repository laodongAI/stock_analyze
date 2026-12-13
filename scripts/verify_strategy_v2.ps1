[CmdletBinding()]
param(
    [switch]$SkipFrontend
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$tempDb = Join-Path $env:TEMP ("strategy-v2-verify-" + [guid]::NewGuid().ToString("N") + ".db")
$previousStrategyDb = $env:STRATEGY_V2_DB_PATH
$previousBytecode = $env:PYTHONDONTWRITEBYTECODE
$v1DbFiles = @(
    (Join-Path $repoRoot "data_cache/store.db"),
    (Join-Path $repoRoot "data_cache/store.db-wal"),
    (Join-Path $repoRoot "data_cache/store.db-shm")
)
$v1DbBefore = @{}
foreach ($file in $v1DbFiles) {
    if (Test-Path $file) {
        $item = Get-Item $file
        $v1DbBefore[$file] = @{ Exists = $true; Length = $item.Length; LastWriteTimeUtc = $item.LastWriteTimeUtc }
    }
    else {
        $v1DbBefore[$file] = @{ Exists = $false; Length = 0; LastWriteTimeUtc = $null }
    }
}

try {
    Set-Location $repoRoot
    $env:STRATEGY_V2_DB_PATH = $tempDb
    $env:PYTHONDONTWRITEBYTECODE = "1"

    if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
        throw "Python was not found on PATH. Activate the project's Python/conda environment first."
    }

    Write-Host "== Strategy V2 backend tests ==" -ForegroundColor Cyan
    python -m pytest -q tests/strategy_v2
    if ($LASTEXITCODE -ne 0) {
        throw "Strategy V2 backend tests failed (exit code $LASTEXITCODE)."
    }

    if (-not $SkipFrontend) {
        if (-not (Get-Command pnpm -ErrorAction SilentlyContinue)) {
            throw "pnpm was not found on PATH. Install/activate pnpm 9 before frontend validation."
        }
        Write-Host "== Frontend typecheck and production build ==" -ForegroundColor Cyan
        Push-Location (Join-Path $repoRoot "frontend")
        try {
            pnpm run build
            if ($LASTEXITCODE -ne 0) {
                throw "Frontend build failed (exit code $LASTEXITCODE)."
            }
        }
        finally {
            Pop-Location
        }
    }

    Write-Host "Strategy V2 verification completed successfully." -ForegroundColor Green
}
finally {
    $v1DbChange = $null
    foreach ($file in $v1DbFiles) {
        $before = $v1DbBefore[$file]
        $existsNow = Test-Path $file
        if ($before.Exists -ne $existsNow) {
            $v1DbChange = "V1 database file presence changed during verification: $file"
            break
        }
        if ($existsNow) {
            $after = Get-Item $file
            if ($before.Length -ne $after.Length -or $before.LastWriteTimeUtc -ne $after.LastWriteTimeUtc) {
                $v1DbChange = "V1 database file was modified during verification: $file"
                break
            }
        }
    }

    if ($null -eq $previousStrategyDb) {
        Remove-Item Env:STRATEGY_V2_DB_PATH -ErrorAction SilentlyContinue
    }
    else {
        $env:STRATEGY_V2_DB_PATH = $previousStrategyDb
    }

    if ($null -eq $previousBytecode) {
        Remove-Item Env:PYTHONDONTWRITEBYTECODE -ErrorAction SilentlyContinue
    }
    else {
        $env:PYTHONDONTWRITEBYTECODE = $previousBytecode
    }

    Get-ChildItem -Path ($tempDb + "*") -ErrorAction SilentlyContinue |
        Remove-Item -Force -ErrorAction SilentlyContinue

    if ($null -ne $v1DbChange) {
        throw $v1DbChange
    }
}
