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
