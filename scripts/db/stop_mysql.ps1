[CmdletBinding()]
param(
    [string]$MySqlExe = "D:\Program Files\MySQL\MySQL Server 8.3\bin\mysqld.exe",
    [string]$MyIni = "F:\mysql_data\my.ini",
    [int]$WaitSeconds = 45,
    [string]$User = "root",
    [string]$LoginPath = ""
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "_common.ps1")
$config = Get-MySqlConfig -IniPath $MyIni
$exe = Get-MySqlExecutable -Path $MySqlExe
$processes = @(Get-MySqlTargetProcesses -ExecutablePath $exe -IniPath $config.IniPath)
if ($processes.Count -eq 0) {
    $owners = @(Get-TcpListenerOwner -Port $config.Port)
    if ($owners.Count -gt 0) { throw "端口 $($config.Port) 被 PID $($owners -join ',') 占用，但不是指定的目标实例；拒绝停止。" }
    Write-Host "目标 MySQL 已停止。"
    return
}
$targetPids = @($processes | ForEach-Object { [int]$_.ProcessId })
$owners = @(Get-TcpListenerOwner -Port $config.Port)
if ($owners.Count -eq 0 -or @($owners | Where-Object { $_ -in $targetPids }).Count -eq 0) {
    throw "目标进程存在，但端口 $($config.Port) 的监听 PID 不属于该目标实例；拒绝发送 shutdown，防止关闭错误的 MySQL 实例。"
}
$admin = Join-Path (Split-Path -Parent $exe) "mysqladmin.exe"
if (-not (Test-Path -LiteralPath $admin -PathType Leaf)) { throw "未找到 mysqladmin.exe；为避免破坏数据库，本脚本不会强制结束 mysqld。" }
$mysqlArgs = @("--protocol=tcp","--host=127.0.0.1","--port=$($config.Port)")
if ($LoginPath) { $mysqlArgs += "--login-path=$LoginPath" }
else { $mysqlArgs += "--user=$User";$mysqlArgs += "-p";Write-Host "请输入 MySQL $User 账号密码以执行正常 shutdown（密码不会写入命令参数或日志）。" }
$mysqlArgs += "shutdown"
& $admin @mysqlArgs
if ($LASTEXITCODE -ne 0) { throw "mysqladmin shutdown 失败（exit=$LASTEXITCODE）。未强制结束进程；请检查账号权限或服务管理状态。" }
$deadline = (Get-Date).AddSeconds($WaitSeconds)
do {
    Start-Sleep -Milliseconds 500
    $remaining = @(Get-MySqlTargetProcesses -ExecutablePath $exe -IniPath $config.IniPath)
    if ($remaining.Count -eq 0) { Write-Host "MySQL 已正常停止；未使用强制终止。"; return }
} while ((Get-Date) -lt $deadline)
throw "已发送 shutdown，但目标进程在 $WaitSeconds 秒内未退出。请检查 MySQL 错误日志；脚本未强制结束进程。"
