param([switch]$SkipFrontendInstall)
$ErrorActionPreference = "Continue"
$repoRoot = Split-Path -Parent $PSScriptRoot
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$outputDir = Join-Path $repoRoot "artifacts\verification\windows-$stamp"
New-Item -ItemType Directory -Path $outputDir -Force | Out-Null
$results = [ordered]@{}
function Invoke-LoggedCommand {
    param([string]$Name, [string]$WorkingDirectory, [string]$Executable, [string[]]$Arguments)
    $logPath = Join-Path $outputDir "$Name.log"
    Push-Location $WorkingDirectory
    try {
        if (-not (Get-Command $Executable -ErrorAction SilentlyContinue)) {
            "Executable not found: $Executable" | Set-Content $logPath -Encoding UTF8
            $exitCode = 127
        } else {
            & $Executable @Arguments 2>&1 | Tee-Object -FilePath $logPath
            $exitCode = $LASTEXITCODE
        }
    } catch {
        $_ | Out-String | Tee-Object -FilePath $logPath -Append
        $exitCode = 1
    } finally { Pop-Location }
    $results[$Name] = [int]$exitCode
    Write-Host "$Name exit code: $exitCode"
}
Push-Location $repoRoot
try {
    $head = (& git rev-parse HEAD 2>$null)
    "commit=$head" | Set-Content (Join-Path $outputDir "environment.txt") -Encoding UTF8
    "python=$((& python --version 2>&1) -join ' ')" | Add-Content (Join-Path $outputDir "environment.txt")
    "node=$((& node --version 2>&1) -join ' ')" | Add-Content (Join-Path $outputDir "environment.txt")
    "pnpm=$((& pnpm --version 2>&1) -join ' ')" | Add-Content (Join-Path $outputDir "environment.txt")
} finally { Pop-Location }
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONPATH = "$(Join-Path $repoRoot 'backend');$repoRoot"
Invoke-LoggedCommand "backend-import-smoke" $repoRoot "python" @("-c", "from app.main import create_app; app = create_app(); assert app.routes; print('ASGI routes:', len(app.routes))")
Invoke-LoggedCommand "pytest" $repoRoot "python" @("-m", "pytest", "-q", "-p", "no:cacheprovider")
if (-not $SkipFrontendInstall) {
    Invoke-LoggedCommand "frontend-install" (Join-Path $repoRoot "frontend") "pnpm" @("install", "--frozen-lockfile")
}
Invoke-LoggedCommand "frontend-build" (Join-Path $repoRoot "frontend") "pnpm" @("run", "build")
$summaryPath = Join-Path $outputDir "summary.json"
$results | ConvertTo-Json -Depth 5 | Set-Content $summaryPath -Encoding UTF8
Write-Host "Verification logs: $outputDir"
$failed = @($results.GetEnumerator() | Where-Object { $_.Value -ne 0 })
if ($failed.Count -gt 0) {
    $failedNames = @($failed | ForEach-Object { $_.Key })
    Write-Host "Verification failed: $($failedNames -join ', ')" -ForegroundColor Red
    exit 1
}
Write-Host "All requested verification commands completed successfully." -ForegroundColor Green
exit 0
