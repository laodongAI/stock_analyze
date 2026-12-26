[CmdletBinding()]
param(
    [ValidateSet("status","start","stop")][string]$Action = "status",
    [string]$MySqlExe = "D:\Program Files\MySQL\MySQL Server 8.3\bin\mysqld.exe",
    [string]$MyIni = "F:\mysql_data\my.ini",
    [string]$MySqlLoginPath = "",
    [string]$MongoServiceName = "",
    [string]$RedisServiceName = "",
    [switch]$SkipMongo,
    [switch]$SkipRedis
)
$ErrorActionPreference = "Stop"
function Resolve-OptionalService {
    param([string]$ExplicitName,[string]$Pattern,[string]$Label)
    if ($ExplicitName) { return Get-Service -Name $ExplicitName -ErrorAction Stop }
    $matches = @(Get-Service -ErrorAction SilentlyContinue | Where-Object { $_.Name -match $Pattern -or $_.DisplayName -match $Pattern })
    if ($matches.Count -gt 1) { throw "$Label 匹配到多个 Windows 服务：$($matches.Name -join ',')。请显式指定服务名。" }
    if ($matches.Count -eq 1) { return $matches[0] }
    return $null
}
function Wait-ServiceState {
    param([string]$Name,[string]$Desired,[int]$Seconds=30)
    $deadline=(Get-Date).AddSeconds($Seconds)
    do {
        $s=Get-Service -Name $Name -ErrorAction Stop
        if ($s.Status.ToString() -eq $Desired) { return $true }
        Start-Sleep -Milliseconds 500
    } while ((Get-Date) -lt $deadline)
    return $false
}
$mongo = if ($SkipMongo) { $null } else { Resolve-OptionalService -ExplicitName $MongoServiceName -Pattern '^(MongoDB|MongoDBServer)$' -Label "MongoDB" }
$redis = if ($SkipRedis) { $null } else { Resolve-OptionalService -ExplicitName $RedisServiceName -Pattern '^(Redis|RedisServer|Memurai)$' -Label "Redis" }
$services = @(
    [pscustomobject]@{Name="MongoDB";Service=$mongo;Port=27017;Skipped=[bool]$SkipMongo},
    [pscustomobject]@{Name="Redis";Service=$redis;Port=6379;Skipped=[bool]$SkipRedis}
)
$mysqlStatusScript = Join-Path $PSScriptRoot "status_mysql.ps1"
$mysqlStartScript = Join-Path $PSScriptRoot "start_mysql.ps1"
$mysqlStopScript = Join-Path $PSScriptRoot "stop_mysql.ps1"
if ($Action -eq "status") {
    & $mysqlStatusScript -MySqlExe $MySqlExe -MyIni $MyIni
    foreach ($item in $services) {
        if ($item.Skipped) { [pscustomobject]@{service=$item.Name;state="SKIPPED"} | ConvertTo-Json -Compress; continue }
        if (-not $item.Service) {
            $tcp=Test-NetConnection 127.0.0.1 -Port $item.Port -InformationLevel Quiet -WarningAction SilentlyContinue
            $state=if ($tcp) {"LISTENING_UNMANAGED"} else {"NOT_CONFIGURED"}
            [pscustomobject]@{service=$item.Name;state=$state;port=$item.Port} | ConvertTo-Json -Compress
            continue
        }
        $tcp=Test-NetConnection 127.0.0.1 -Port $item.Port -InformationLevel Quiet -WarningAction SilentlyContinue
        [pscustomobject]@{service=$item.Name;state=$item.Service.Status.ToString().ToUpperInvariant();service_name=$item.Service.Name;port=$item.Port;tcp_ready=$tcp} | ConvertTo-Json -Compress
    }
    return
}
if ($Action -eq "start") {
    & $mysqlStartScript -MySqlExe $MySqlExe -MyIni $MyIni
    foreach ($item in $services) {
        if ($item.Skipped) { Write-Warning "$($item.Name) 按参数跳过。"; continue }
        if (-not $item.Service) {
            $tcp=Test-NetConnection 127.0.0.1 -Port $item.Port -InformationLevel Quiet -WarningAction SilentlyContinue
            if ($tcp) { Write-Host "$($item.Name) 端口已监听，但未识别 Windows 服务；保持现状。" }
            else { Write-Warning "$($item.Name) 未发现匹配 Windows 服务且端口未监听；需要提供现有启动脚本或服务名，当前不猜测启动命令。" }
            continue
        }
        $svc=Get-Service -Name $item.Service.Name
        if ($svc.Status -eq "Running") { Write-Host "$($item.Name) 已运行，跳过启动。"; continue }
        Start-Service -Name $svc.Name
        if (-not (Wait-ServiceState -Name $svc.Name -Desired "Running")) { throw "$($item.Name) 服务启动超时。" }
        if (-not (Test-NetConnection 127.0.0.1 -Port $item.Port -InformationLevel Quiet -WarningAction SilentlyContinue)) { throw "$($item.Name) 服务状态为 Running，但端口 $($item.Port) 未就绪。" }
        Write-Host "$($item.Name) 已启动并通过 TCP 检查。"
    }
    return
}
$stopItems=@($services | Where-Object { $_.Service })
[array]::Reverse($stopItems)
foreach ($item in $stopItems) {
    $svc=Get-Service -Name $item.Service.Name
    if ($svc.Status -ne "Stopped") {
        Stop-Service -Name $svc.Name
        if (-not (Wait-ServiceState -Name $svc.Name -Desired "Stopped")) { throw "$($item.Name) 停止超时。" }
    }
}
& $mysqlStopScript -MySqlExe $MySqlExe -MyIni $MyIni -LoginPath $MySqlLoginPath
