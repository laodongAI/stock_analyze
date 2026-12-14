[CmdletBinding()]
param(
    [switch]$CleanupLegacy
)

$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PreviousPythonPath = $env:PYTHONPATH
$BackendPythonRoot = Join-Path $ProjectRoot "backend"

try {
    Set-Location $ProjectRoot
    if ($PreviousPythonPath) {
        $env:PYTHONPATH = "$BackendPythonRoot;$ProjectRoot;$PreviousPythonPath"
    }
    else {
        $env:PYTHONPATH = "$BackendPythonRoot;$ProjectRoot"
    }

    if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
        throw "Python was not found. Activate the project's Python environment first."
    }
    if (-not (Get-Command pnpm -ErrorAction SilentlyContinue)) {
        throw "pnpm was not found. Install pnpm 9 before running frontend validation."
    }

    Write-Host "== Verify imports resolve from backend/ ==" -ForegroundColor Cyan
    python -c "from pathlib import Path; import server, stock_analysis; root=Path.cwd()/'backend'; assert Path(server.__file__).resolve().parent == root/'server'; assert Path(stock_analysis.__file__).resolve().parent == root/'stock_analysis'; print('server and stock_analysis resolve from backend/')"
    if ($LASTEXITCODE -ne 0) { throw "Backend package import/path verification failed." }

    Write-Host "== Full backend pytest suite ==" -ForegroundColor Cyan
    python -m pytest -q
    if ($LASTEXITCODE -ne 0) { throw "Backend pytest failed (exit code $LASTEXITCODE)." }

    Write-Host "== Frontend typecheck and production build ==" -ForegroundColor Cyan
    Push-Location (Join-Path $ProjectRoot "frontend")
    try {
        pnpm run build
        if ($LASTEXITCODE -ne 0) { throw "Frontend build failed (exit code $LASTEXITCODE)." }
    }
    finally {
        Pop-Location
    }

    $distIndex = Join-Path $BackendPythonRoot "server/dist/index.html"
    if (-not (Test-Path $distIndex)) {
        throw "Frontend build did not produce backend/server/dist/index.html."
    }

    if ($CleanupLegacy) {
        $legacyChanges = & git -C $ProjectRoot status --porcelain -- server stock_analysis
        if ($LASTEXITCODE -ne 0) { throw "Unable to inspect legacy directory worktree state." }
        if ($legacyChanges) {
            throw "Legacy server/ or stock_analysis/ contains local changes. Review or back them up before cleanup."
        }

        Write-Host "== Remove legacy root-level directories ==" -ForegroundColor Cyan
        Remove-Item -LiteralPath (Join-Path $ProjectRoot "server") -Recurse -Force
        Remove-Item -LiteralPath (Join-Path $ProjectRoot "stock_analysis") -Recurse -Force
        if ((Test-Path (Join-Path $ProjectRoot "server")) -or
            (Test-Path (Join-Path $ProjectRoot "stock_analysis"))) {
            throw "Legacy directory cleanup did not complete."
        }
        Write-Host "Legacy root-level server/ and stock_analysis/ removed." -ForegroundColor Green
    }
    else {
        Write-Host "Validation passed. Legacy directories are retained; rerun with -CleanupLegacy to remove them." -ForegroundColor Yellow
    }
}
finally {
    $env:PYTHONPATH = $PreviousPythonPath
}
