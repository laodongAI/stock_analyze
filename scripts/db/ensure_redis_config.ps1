[CmdletBinding()]
param(
    [string]$RedisServerExe = "D:\tools\Redis-x64-3.2.100\redis-server.exe",
    [string]$RedisConfig = ""
)
$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath $RedisServerExe -PathType Leaf)) {
    throw "Redis server executable not found: $RedisServerExe"
}
$installDir = Split-Path -Parent (Resolve-Path -LiteralPath $RedisServerExe).Path

if (-not [string]::IsNullOrWhiteSpace($RedisConfig)) {
    if (Test-Path -LiteralPath $RedisConfig -PathType Leaf) {
        $selected = (Resolve-Path -LiteralPath $RedisConfig).Path
        Write-Output ([pscustomobject]@{ state="EXISTING_CONFIG_SELECTED"; config_file=$selected; created=$false } | ConvertTo-Json -Compress)
        return
    }
    throw "Explicit Redis config path does not exist; refusing to create an unexpected file: $RedisConfig"
}

$candidates = @("redis.windows.conf", "redis.conf", "redis.windows-service.conf")
foreach ($name in $candidates) {
    $candidate = Join-Path $installDir $name
    if (Test-Path -LiteralPath $candidate -PathType Leaf) {
        $portValues = @(Get-Content -LiteralPath $candidate | ForEach-Object {
            $line = $_.Trim()
            if ($line -match '^port\s+(?<port>\d+)\s*(?:#.*)?$') { [int]$Matches.port }
        } | Where-Object { $_ -ne $null })
        $ports = @($portValues | Select-Object -Unique)
        if ($ports.Count -gt 1) { throw "Existing Redis config contains conflicting port values: $candidate" }
        $port = if ($ports.Count -eq 1) { [int]$ports[0] } else { 6379 }
        Write-Output ([pscustomobject]@{ state="EXISTING_CONFIG_SELECTED"; config_file=(Resolve-Path -LiteralPath $candidate).Path; port=$port; created=$false } | ConvertTo-Json -Compress)
        return
    }
}

$configPath = Join-Path $installDir "redis.windows.conf"
$dataDir = Join-Path $installDir "data"
New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
$portableDataDir = $dataDir.Replace("\", "/")
$portableLogPath = (Join-Path $installDir "redis.log").Replace("\", "/")

$config = @(
    "# Generated for the local stock_analyze development environment.",
    "# Review before first start. This file is not applied until Redis is started.",
    "bind 127.0.0.1",
    "protected-mode yes",
    "port 6379",
    "timeout 0",
    "tcp-keepalive 300",
    "loglevel notice",
    ('logfile "' + $portableLogPath + '"'),
    "databases 16",
    "save 900 1",
    "save 300 10",
    "save 60 10000",
    "stop-writes-on-bgsave-error yes",
    "rdbcompression yes",
    "rdbchecksum yes",
    "dbfilename dump.rdb",
    ('dir "' + $portableDataDir + '"'),
    "appendonly no"
)
Set-Content -LiteralPath $configPath -Value $config -Encoding ASCII
Write-Output ([pscustomobject]@{
    state="CONFIG_CREATED_NOT_STARTED"
    config_file=$configPath
    data_directory=$dataDir
    log_file=(Join-Path $installDir "redis.log")
    port=6379
    bind="127.0.0.1"
    rdb_persistence=$true
    aof_enabled=$false
    created=$true
} | ConvertTo-Json -Compress)
