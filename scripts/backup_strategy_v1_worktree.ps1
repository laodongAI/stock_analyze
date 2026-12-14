[CmdletBinding()]
param(
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [string]$BackupRoot = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path $RepoRoot).Path
if (-not (Test-Path (Join-Path $RepoRoot ".git"))) {
    throw "RepoRoot is not a Git working tree: $RepoRoot"
}
if (-not $BackupRoot) {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $parent = Split-Path $RepoRoot -Parent
    $BackupRoot = Join-Path $parent ("stock-analysis-v1-worktree-backup-" + $stamp)
}
$BackupRoot = [System.IO.Path]::GetFullPath($BackupRoot)
$repoPrefix = $RepoRoot.TrimEnd('\','/') + [System.IO.Path]::DirectorySeparatorChar
if ($BackupRoot.Equals($RepoRoot, [System.StringComparison]::OrdinalIgnoreCase) -or
    $BackupRoot.StartsWith($repoPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "BackupRoot must be outside the repository: $BackupRoot"
}
if (Test-Path $BackupRoot) {
    throw "Backup destination already exists; refusing to overwrite: $BackupRoot"
}
New-Item -ItemType Directory -Path $BackupRoot | Out-Null

function Invoke-GitText([string[]]$GitArgs) {
    $output = & git -C $RepoRoot @GitArgs 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "git $($GitArgs -join ' ') failed: $($output -join [Environment]::NewLine)"
    }
    return ($output -join [Environment]::NewLine)
}

$meta = @()
$meta += "repo=$RepoRoot"
$meta += "captured_at=$((Get-Date).ToString('o'))"
$meta += "branch=$(Invoke-GitText @('branch','--show-current'))"
$meta += "head=$(Invoke-GitText @('rev-parse','HEAD'))"
$meta += "remotes:"
$meta += (Invoke-GitText @('remote','-v'))
$meta += ""
$meta += "status:"
$meta += (Invoke-GitText @('status','--short','--branch'))
$meta | Set-Content -Encoding UTF8 (Join-Path $BackupRoot "repository-state.txt")

# Preserve staged and unstaged changes independently, plus a combined patch.
Invoke-GitText @('diff','--cached','--binary','--output',(Join-Path $BackupRoot 'staged.patch')) | Out-Null
Invoke-GitText @('diff','--binary','--output',(Join-Path $BackupRoot 'unstaged.patch')) | Out-Null
Invoke-GitText @('diff','HEAD','--binary','--output',(Join-Path $BackupRoot 'worktree-vs-head.patch')) | Out-Null

$untrackedRaw = & git -C $RepoRoot ls-files --others --exclude-standard -z
if ($LASTEXITCODE -ne 0) { throw "git ls-files failed" }
$untracked = @()
if ($untrackedRaw) {
    $untracked = ([string]$untrackedRaw).Split([char]0, [System.StringSplitOptions]::RemoveEmptyEntries)
}
$excluded = '(?i)(^|[\\/])(?:\.git|node_modules|\.venv|venv|__pycache__|\.pytest_cache|\.mypy_cache|\.ruff_cache|\.tmp-esbuild|data_cache|dist|build)([\\/]|$)|(^|[\\/])\.env(?:\.|$)|\.(?:db|sqlite|sqlite3|wal|shm|log|pyc)$|(?:secret|credential|token|password)'
$copied = @()
$skipped = @()
foreach ($relative in $untracked) {
    if ($relative -match $excluded) {
        $skipped += $relative
        continue
    }
    $source = Join-Path $RepoRoot $relative
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
        $skipped += $relative
        continue
    }
    $target = Join-Path (Join-Path $BackupRoot "untracked") $relative
    $targetDir = Split-Path $target -Parent
    New-Item -ItemType Directory -Force -Path $targetDir | Out-Null
    Copy-Item -LiteralPath $source -Destination $target
    $copied += $relative
}
$copied | Set-Content -Encoding UTF8 (Join-Path $BackupRoot "untracked-copied.txt")
$skipped | Set-Content -Encoding UTF8 (Join-Path $BackupRoot "untracked-skipped-review.txt")

$hashRows = Get-ChildItem -LiteralPath $BackupRoot -File -Recurse |
    Where-Object { $_.Name -ne "sha256-manifest.csv" } |
    ForEach-Object {
        $hash = Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256
        [PSCustomObject]@{
            RelativePath = $_.FullName.Substring($BackupRoot.Length).TrimStart('\','/')
            Length = $_.Length
            SHA256 = $hash.Hash
        }
    }
$hashRows | Export-Csv -NoTypeInformation -Encoding UTF8 (Join-Path $BackupRoot "sha256-manifest.csv")

Write-Host "Backup created: $BackupRoot" -ForegroundColor Green
Write-Host "Copied untracked files: $($copied.Count)"
Write-Host "Skipped untracked files for manual review: $($skipped.Count)"
Write-Host "No repository files were modified or deleted."
