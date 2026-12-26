[CmdletBinding()]
param(
    [string]$MySqlExe = "D:\Program Files\MySQL\MySQL Server 8.3\bin\mysqld.exe",
    [string]$MyIni = "F:\mysql_data\my.ini",
    [int]$Port = 0
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "_common.ps1")
$config = Get-MySqlConfig -IniPath $MyIni
if ($Port -le 0) { $Port = $config.Port }
$exe = Get-MySqlExecutable -Path $MySqlExe
$processes = @(Get-MySqlTargetProcesses -ExecutablePath $exe -IniPath $config.IniPath)
$owners = @(Get-TcpListenerOwner -Port $Port)
$tcpReady = Test-TcpPort -Port $Port
$targetPids = @($processes | ForEach-Object { [int]$_.ProcessId })
$ownedByTarget = @($owners | Where-Object { $_ -in $targetPids }).Count -gt 0
$state = "STOPPED"
if ($owners.Count -gt 0 -and -not $ownedByTarget) { $state = "PORT_CONFLICT" }
elseif ($ownedByTarget -and $tcpReady) { $state = "RUNNING" }
elseif ($processes.Count -gt 0) { $state = "STARTING_OR_FAILED" }
elseif ($tcpReady) { $state = "UNKNOWN_LISTENER" }
[pscustomobject]@{
    service="mysql";state=$state;executable=$exe;config_file=$config.IniPath
    configured_port=$config.Port;checked_port=$Port;datadir=$config.DataDir
    log_error=$config.LogError;pid_file=$config.PidFile
    target_process_ids=$targetPids;listener_process_ids=$owners;tcp_ready=$tcpReady
    duplicate_mysqld_options=$config.DuplicateOptions;checked_at=(Get-Date).ToString("o")
} | ConvertTo-Json -Depth 6
