[CmdletBinding()]
param(
    [string]$MySqlExe = "D:\Program Files\MySQL\MySQL Server 8.3\bin\mysqld.exe",
    [string]$MyIni = "F:\mysql_data\my.ini",
    [int]$WaitSeconds = 90
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "_common.ps1")
$config = Get-MySqlConfig -IniPath $MyIni
$exe = Get-MySqlExecutable -Path $MySqlExe
$owners = @(Get-TcpListenerOwner -Port $config.Port)
$allMySqlProcesses = @(Get-CimInstance Win32_Process -Filter "Name='mysqld.exe'" -ErrorAction SilentlyContinue)
$processes = @(Get-MySqlTargetProcesses -ExecutablePath $exe -IniPath $config.IniPath)
$targetPids = @($processes | ForEach-Object { [int]$_.ProcessId })
$otherMySqlPids = @($allMySqlProcesses | Where-Object { $_.ProcessId -notin $targetPids } | ForEach-Object { [int]$_.ProcessId })
if ($otherMySqlPids.Count -gt 0) {
    throw "检测到其他 mysqld.exe 实例（PID: $($otherMySqlPids -join ',')），当前脚本无法确认其 datadir/config；为避免重复实例，拒绝启动。"
}
if ($owners.Count -gt 0 -and @($owners | Where-Object { $_ -in $targetPids }).Count -eq 0) {
    throw "端口 $($config.Port) 已被其他进程占用（PID: $($owners -join ',')），拒绝启动，未结束任何进程。"
}
if ($processes.Count -eq 0) {
    $argument = '--defaults-file="' + $config.IniPath + '"'
    $started = Start-Process -FilePath $exe -ArgumentList $argument -WorkingDirectory (Split-Path -Parent $exe) -WindowStyle Hidden -PassThru
    Write-Host "已提交 MySQL 启动请求，PID=$($started.Id)。"
} else {
    Write-Host "检测到目标 MySQL 进程已存在：$($targetPids -join ',')。不重复启动。"
}
if (-not (Wait-TcpPort -Port $config.Port -TimeoutSeconds $WaitSeconds)) {
    $current = @(Get-MySqlTargetProcesses -ExecutablePath $exe -IniPath $config.IniPath)
    $ids = @($current | ForEach-Object { $_.ProcessId })
    throw "MySQL 未在 $WaitSeconds 秒内监听端口 $($config.Port)。目标进程 PID=$($ids -join ',')。请检查 my.ini 指定的错误日志；脚本未强制结束进程。"
}
$ownersAfter = @(Get-TcpListenerOwner -Port $config.Port)
$processesAfter = @(Get-MySqlTargetProcesses -ExecutablePath $exe -IniPath $config.IniPath)
$targetAfter = @($processesAfter | ForEach-Object { [int]$_.ProcessId })
if (@($ownersAfter | Where-Object { $_ -in $targetAfter }).Count -eq 0) {
    throw "端口 $($config.Port) 虽可连接，但监听 PID 不属于目标 mysqld 实例；拒绝报告启动成功。"
}
Write-Host "MySQL TCP 就绪：127.0.0.1:$($config.Port)，目标 PID=$($targetAfter -join ',')。"
Write-Host "注意：TCP 就绪不等于已通过账号认证的 SQL 查询；数据库身份审计另行执行。"
