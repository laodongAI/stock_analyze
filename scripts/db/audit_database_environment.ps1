[CmdletBinding()]
param(
    [string]$MySqlExe = "D:\Program Files\MySQL\MySQL Server 8.3\bin\mysqld.exe",
    [string]$MyIni = "F:\mysql_data\my.ini",
    [string]$MySqlLoginPath = "stock-analyze-audit",
    [string]$OutputDirectory = ""
)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $OutputDirectory) { $OutputDirectory = Join-Path $root "data_cache\database_audit" }
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
function Get-ApplicationPath([string]$Name) {
    $command = Get-Command -Name $Name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -eq $command) { return $null }
    return $command.Path
}
$results = [ordered]@{generated_at=(Get-Date).ToString("o");host=$env:COMPUTERNAME;safety="READ_ONLY_NO_DDL_NO_MIGRATION_NO_DATA_CHANGES";services=@()}
function Add-Result($value) { $script:results.services += $value }
function Get-PortOwner([int]$port) { @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique) }
try {
    . (Join-Path $PSScriptRoot "_common.ps1")
    $cfg=Get-MySqlConfig -IniPath $MyIni
    $exe=Get-MySqlExecutable -Path $MySqlExe
    $procs=@(Get-MySqlTargetProcesses -ExecutablePath $exe -IniPath $cfg.IniPath)
    $owners=Get-PortOwner $cfg.Port
    $mysql=[ordered]@{name="mysql";port=$cfg.Port;process_ids=@($procs | ForEach-Object {$_.ProcessId});listener_process_ids=$owners;tcp_ready=(Test-TcpPort -Port $cfg.Port);executable=$exe;config_file=$cfg.IniPath;datadir=$cfg.DataDir;log_error=$cfg.LogError;duplicate_mysqld_options=$cfg.DuplicateOptions;sql_inventory_state="NOT_RUN"}
    $client=Join-Path (Split-Path -Parent $exe) "mysql.exe"
    if ($mysql.tcp_ready -and (Test-Path -LiteralPath $client) -and $MySqlLoginPath) {
        $query="SELECT VERSION(), @@hostname, @@port, @@datadir; SELECT TABLE_SCHEMA, ENGINE, COUNT(*) FROM information_schema.TABLES WHERE TABLE_TYPE='BASE TABLE' GROUP BY TABLE_SCHEMA, ENGINE ORDER BY TABLE_SCHEMA, ENGINE; SELECT SCHEMA_NAME FROM information_schema.SCHEMATA ORDER BY SCHEMA_NAME;"
        $output=& $client "--login-path=$MySqlLoginPath" --protocol=tcp --host=127.0.0.1 "--port=$($cfg.Port)" --batch --raw --skip-column-names -e $query 2>&1
        if ($LASTEXITCODE -eq 0) { $mysql.sql_inventory_state="SUCCESS";$mysql.sql_inventory=@($output | ForEach-Object {[string]$_}) }
        else { $mysql.sql_inventory_state="AUTH_OR_QUERY_FAILED";$mysql.sql_inventory_error="mysql client returned non-zero; credentials and raw output intentionally omitted." }
    } else { $mysql.sql_inventory_state="SKIPPED_LOGIN_PATH_OR_CLIENT_UNAVAILABLE" }
    Add-Result $mysql
} catch { Add-Result ([ordered]@{name="mysql";state="ERROR";error=$_.Exception.Message}) }
try {
    $port=27017;$owners=Get-PortOwner $port
    $mongoExe=Get-ApplicationPath "mongod.exe"
    $shell=Get-ApplicationPath "mongosh.exe"
    $item=[ordered]@{name="mongodb";port=$port;listener_process_ids=$owners;tcp_ready=(Test-TcpPort -Port $port);deployment_mode="UNKNOWN";database_inventory_state="SKIPPED"}
    if ($mongoExe) { $v=& $mongoExe --version 2>&1 | Select-Object -First 2;$item.version_output=@($v | ForEach-Object {[string]$_}) } else {$item.version_state="mongod.exe_not_on_PATH"}
    if ($item.tcp_ready -and $shell) {
        $js='const a=db.adminCommand({listDatabases:1,nameOnly:true}); const h=db.adminCommand({hello:1}); print(JSON.stringify({databases:a.databases.map(x=>x.name),setName:h.setName||null,isWritablePrimary:h.isWritablePrimary||false,standalone:!h.setName}));'
        $out=& $shell "mongodb://127.0.0.1:$port/admin" --quiet --eval $js 2>&1
        if ($LASTEXITCODE -eq 0) {$item.database_inventory_state="SUCCESS";$item.metadata_output=@($out | ForEach-Object {[string]$_})}
        else {$item.database_inventory_state="AUTH_OR_QUERY_FAILED";$item.error="mongosh returned non-zero; output omitted."}
    } elseif ($item.tcp_ready -and -not $shell) { $item.database_inventory_state="mongosh.exe_not_on_PATH" }
    Add-Result $item
} catch { Add-Result ([ordered]@{name="mongodb";state="ERROR";error=$_.Exception.Message}) }
try {
    $port=6379;$owners=Get-PortOwner $port
    $cli=Get-ApplicationPath "redis-cli.exe"
    $item=[ordered]@{name="redis";port=$port;listener_process_ids=$owners;tcp_ready=(Test-TcpPort -Port $port);metadata_state="SKIPPED"}
    if ($cli -and $item.tcp_ready) {
        $server=& $cli -h 127.0.0.1 -p $port INFO server 2>&1
        $persist=& $cli -h 127.0.0.1 -p $port INFO persistence 2>&1
        $size=& $cli -h 127.0.0.1 -p $port DBSIZE 2>&1
        if ($LASTEXITCODE -eq 0) {
            $item.metadata_state="SUCCESS"
            $item.server_info=@($server | Where-Object {$_ -match '^(redis_version|redis_mode|process_id|uptime_in_seconds):'} | ForEach-Object {[string]$_})
            $item.persistence_info=@($persist | Where-Object {$_ -match '^(loading|rdb_changes_since_last_save|rdb_last_save_time|aof_enabled|aof_rewrite_in_progress):'} | ForEach-Object {[string]$_})
            $item.dbsize=@($size | ForEach-Object {[string]$_})
        } else {$item.metadata_state="AUTH_OR_QUERY_FAILED";$item.error="redis-cli returned non-zero; output omitted."}
    } elseif (-not $cli) {$item.metadata_state="redis-cli_not_on_PATH"}
    Add-Result $item
} catch { Add-Result ([ordered]@{name="redis";state="ERROR";error=$_.Exception.Message}) }
$jsonPath=Join-Path $OutputDirectory "database_environment_audit.json"
$txtPath=Join-Path $OutputDirectory "database_environment_audit.txt"
$json=$results | ConvertTo-Json -Depth 10
Set-Content -LiteralPath $jsonPath -Value $json -Encoding UTF8
$lines=@("Database environment audit","Generated: $($results.generated_at)","Safety: $($results.safety)","")
foreach ($service in $results.services) {
    $lines += "[$($service.name)]"
    foreach ($property in $service.Keys) {
        if ($property -match "password|secret|token|connection|string|credential") { continue }
        if ($service[$property] -is [System.Collections.IDictionary]) {$lines += "$property : $($service[$property] | ConvertTo-Json -Compress -Depth 5)"}
        elseif ($service[$property] -is [array]) {$lines += "$property : $($service[$property] -join '; ')"}
        else {$lines += "$property : $($service[$property])"}
    }
    $lines += ""
}
Set-Content -LiteralPath $txtPath -Value $lines -Encoding UTF8
Write-Host "Read-only audit report generated:"
Write-Host $jsonPath
Write-Host $txtPath
Write-Host "Safety: no DDL, migrations, business-table writes, Redis key reads, or MongoDB document reads."
