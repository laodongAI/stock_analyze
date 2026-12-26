Set-StrictMode -Version Latest

function Get-MySqlConfig {
    param([Parameter(Mandatory)][string]$IniPath)
    if (-not (Test-Path -LiteralPath $IniPath -PathType Leaf)) { throw "MySQL 配置文件不存在：$IniPath" }
    $section = ""
    $values = @{}
    $duplicates = @{}
    foreach ($line in Get-Content -LiteralPath $IniPath) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith("#") -or $trimmed.StartsWith(";")) { continue }
        if ($trimmed -match '^\[(?<name>[^\]]+)\]$') { $section = $Matches.name.Trim().ToLowerInvariant(); continue }
        if ($section -notin @("mysqld", "server")) { continue }
        if ($trimmed -match '^(?<key>[A-Za-z0-9_-]+)\s*=\s*(?<value>.*)$') {
            $key = $Matches.key.ToLowerInvariant()
            $value = $Matches.value.Trim().Trim('"').Trim("'")
            if ($values.ContainsKey($key)) {
                if (-not $duplicates.ContainsKey($key)) { $duplicates[$key] = @($values[$key]) }
                $duplicates[$key] += $value
            }
            $values[$key] = $value
        }
    }
    $port = 3306
    if ($values.ContainsKey("port")) {
        $parsed = 0
        if (-not [int]::TryParse([string]$values["port"], [ref]$parsed) -or $parsed -lt 1 -or $parsed -gt 65535) { throw "my.ini 中 mysqld.port 无效" }
        $port = $parsed
    }
    [pscustomobject]@{
        IniPath = (Resolve-Path -LiteralPath $IniPath).Path
        Port = $port
        DataDir = if ($values.ContainsKey("datadir")) { [Environment]::ExpandEnvironmentVariables([string]$values["datadir"]).Replace("/", "\") } else { $null }
        LogError = if ($values.ContainsKey("log-error")) { [string]$values["log-error"] } else { $null }
        PidFile = if ($values.ContainsKey("pid-file")) { [string]$values["pid-file"] } else { $null }
        DuplicateOptions = $duplicates
    }
}
function Get-MySqlExecutable {
    param([string]$Path = "D:\Program Files\MySQL\MySQL Server 8.3\bin\mysqld.exe")
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "找不到 mysqld.exe：$Path" }
    (Resolve-Path -LiteralPath $Path).Path
}
function Get-MySqlTargetProcesses {
    param([Parameter(Mandatory)][string]$ExecutablePath,[Parameter(Mandatory)][string]$IniPath)
    $exe = [IO.Path]::GetFullPath($ExecutablePath)
    $ini = [IO.Path]::GetFullPath($IniPath)
    @(Get-CimInstance Win32_Process -Filter "Name='mysqld.exe'" -ErrorAction SilentlyContinue |
        Where-Object {
            $_.ExecutablePath -and
            [string]::Equals([IO.Path]::GetFullPath($_.ExecutablePath), $exe, [StringComparison]::OrdinalIgnoreCase) -and
            $_.CommandLine -and $_.CommandLine.IndexOf($ini, [StringComparison]::OrdinalIgnoreCase) -ge 0
        })
}
function Get-TcpListenerOwner {
    param([Parameter(Mandatory)][int]$Port)
    @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)
}
function Test-TcpPort {
    param([Parameter(Mandatory)][int]$Port,[int]$TimeoutMs=1000)
    $client = [Net.Sockets.TcpClient]::new()
    try {
        $task = $client.ConnectAsync("127.0.0.1",$Port)
        if (-not $task.Wait($TimeoutMs)) { return $false }
        return $client.Connected
    } catch { return $false } finally { $client.Dispose() }
}
function Wait-TcpPort {
    param([int]$Port,[int]$TimeoutSeconds=60)
    $deadline=(Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-TcpPort -Port $Port -TimeoutMs 700) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return $false
}


# Explicit MongoDB / Redis process identity helpers.
function Resolve-DatabaseExecutable {
    param([Parameter(Mandatory)][string]$Path,[Parameter(Mandatory)][string]$Label)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "$Label executable not found: $Path" }
    return (Resolve-Path -LiteralPath $Path).Path
}
function Get-MongoConfigPort {
    param([Parameter(Mandatory)][string]$ConfigPath)
    if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) { throw "MongoDB config not found: $ConfigPath" }
    $values=@(Get-Content -LiteralPath $ConfigPath | ForEach-Object { if ($_ -match '^\s*port\s*:\s*(?<port>\d+)\s*(?:#.*)?$') { [int]$Matches.port } } | Where-Object { $_ -ne $null })
    if ($values.Count -gt 1 -and @($values | Select-Object -Unique).Count -gt 1) { throw "MongoDB config contains conflicting port values." }
    if ($values.Count) { return [int]$values[-1] }
    return 27017
}
function Get-RedisConfigPort {
    param([string]$ConfigPath)
    if ([string]::IsNullOrWhiteSpace($ConfigPath)) { return 6379 }
    if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) { throw "Redis config not found: $ConfigPath" }
    $values=@(Get-Content -LiteralPath $ConfigPath | ForEach-Object { $line=$_.Trim(); if ($line -match '^port\s+(?<port>\d+)\s*(?:#.*)?$') { [int]$Matches.port } } | Where-Object { $_ -ne $null })
    if ($values.Count -gt 1 -and @($values | Select-Object -Unique).Count -gt 1) { throw "Redis config contains conflicting port values." }
    if ($values.Count) { return [int]$values[-1] }
    return 6379
}
function Resolve-RedisConfigPath {
    param([string]$ConfigPath,[Parameter(Mandatory)][string]$ServerExecutablePath)
    if (-not [string]::IsNullOrWhiteSpace($ConfigPath)) {
        if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) { throw "Redis config not found: $ConfigPath" }
        return (Resolve-Path -LiteralPath $ConfigPath).Path
    }
    $directory=Split-Path -Parent ([IO.Path]::GetFullPath($ServerExecutablePath))
    foreach ($name in @("redis.windows.conf","redis.conf","redis.windows-service.conf")) {
        $candidate=Join-Path $directory $name
        if (Test-Path -LiteralPath $candidate -PathType Leaf) { return (Resolve-Path -LiteralPath $candidate).Path }
    }
    return $null
}
function Get-MongoTargetProcesses {
    param([string]$ExecutablePath,[string]$ConfigPath)
    $exe=[IO.Path]::GetFullPath($ExecutablePath);$cfg=[IO.Path]::GetFullPath($ConfigPath)
    @(Get-CimInstance Win32_Process -Filter "Name='mongod.exe'" -ErrorAction SilentlyContinue | Where-Object {
        $_.ExecutablePath -and [string]::Equals([IO.Path]::GetFullPath($_.ExecutablePath),$exe,[StringComparison]::OrdinalIgnoreCase) -and
        $_.CommandLine -and $_.CommandLine.IndexOf($cfg,[StringComparison]::OrdinalIgnoreCase) -ge 0
    })
}
function Get-RedisTargetProcesses {
    param([string]$ExecutablePath,[string]$ConfigPath)
    $exe=[IO.Path]::GetFullPath($ExecutablePath);$name=[IO.Path]::GetFileName($exe)
    @(Get-CimInstance Win32_Process -Filter "Name='$name'" -ErrorAction SilentlyContinue | Where-Object {
        $_.ExecutablePath -and [string]::Equals([IO.Path]::GetFullPath($_.ExecutablePath),$exe,[StringComparison]::OrdinalIgnoreCase) -and $_.CommandLine -and
        $(if ($ConfigPath) { $_.CommandLine.IndexOf([IO.Path]::GetFullPath($ConfigPath),[StringComparison]::OrdinalIgnoreCase) -ge 0 }
          else { $_.CommandLine.Trim() -match ('^"' + [regex]::Escape($exe) + '"$') -or $_.CommandLine.Trim() -match ('^' + [regex]::Escape($exe) + '$') })
    })
}
function Wait-TargetListener {
    param([int]$Port,[scriptblock]$GetTargetProcesses,[int]$TimeoutSeconds=60)
    $deadline=(Get-Date).AddSeconds($TimeoutSeconds)
    do {
        $targets=@(& $GetTargetProcesses);$ids=@($targets | ForEach-Object {[int]$_.ProcessId})
        $owners=@(Get-TcpListenerOwner -Port $Port)
        if ((Test-TcpPort -Port $Port -TimeoutMs 500) -and @($owners | Where-Object {$_ -in $ids}).Count -gt 0) { return $true }
        Start-Sleep -Milliseconds 500
    } while ((Get-Date) -lt $deadline)
    return $false
}
