[CmdletBinding()]
param(
    [ValidateSet("status","start","stop")][string]$Action = "status",
    [string]$MySqlExe = "D:\Program Files\MySQL\MySQL Server 8.3\bin\mysqld.exe",
    [string]$MyIni = "F:\mysql_data\my.ini",
    [string]$MySqlLoginPath = "",
    [string]$MongoExe = "D:\Program Files\MongoDB\Server\7.0\bin\mongod.exe",
    [string]$MongoConfig = "D:\Program Files\MongoDB\Server\7.0\bin\mongod.cfg",
    [string]$MongoShellExe = "D:\Program Files\MongoDB\Server\7.0\bin\mongosh.exe",
    [string]$RedisServerExe = "D:\tools\Redis-x64-3.2.100\redis-server.exe",
    [string]$RedisCliExe = "D:\tools\Redis-x64-3.2.100\redis-cli.exe",
    [string]$RedisConfig = "",
    [string]$MongoServiceName = "",
    [string]$RedisServiceName = "",
    [switch]$SkipMongo,
    [switch]$SkipRedis,
    [int]$WaitSeconds = 60
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "_common.ps1")
function Get-OptionalService([string]$Name,[string]$Pattern) {
    if ($Name) { return Get-Service -Name $Name -ErrorAction Stop }
    $found=@(Get-Service -ErrorAction SilentlyContinue | Where-Object {$_.Name -match $Pattern -or $_.DisplayName -match $Pattern})
    if ($found.Count -gt 1) { throw "Multiple matching Windows services found for $Pattern; specify exact service name." }
    if ($found.Count -eq 1) { return $found[0] }
    return $null
}
function Wait-Service([string]$Name,[string]$State,[int]$Seconds) {
    $until=(Get-Date).AddSeconds($Seconds)
    do { $s=Get-Service -Name $Name -ErrorAction Stop;if($s.Status.ToString() -eq $State){return $true};Start-Sleep -Milliseconds 500 } while((Get-Date)-lt $until)
    return $false
}
$mongoExePath=Resolve-DatabaseExecutable -Path $MongoExe -Label "MongoDB"
$mongoConfigPath=(Resolve-Path -LiteralPath $MongoConfig).Path
$mongoPort=Get-MongoConfigPort -ConfigPath $mongoConfigPath
$redisExePath=Resolve-DatabaseExecutable -Path $RedisServerExe -Label "Redis server"
$redisConfigPath=Resolve-RedisConfigPath -ConfigPath $RedisConfig -ServerExecutablePath $redisExePath
if ([string]::IsNullOrWhiteSpace($redisConfigPath)) {
    throw "No Redis config was found. Run scripts/db/ensure_redis_config.ps1 first; no database process was started or stopped."
}
$redisPort=Get-RedisConfigPort -ConfigPath $redisConfigPath
$mongoService=if($SkipMongo){$null}else{Get-OptionalService $MongoServiceName '^(MongoDB|MongoDBServer)$'}
$redisService=if($SkipRedis){$null}else{Get-OptionalService $RedisServiceName '^(Redis|RedisServer|Memurai)$'}
function Get-MongoTargets { @(Get-MongoTargetProcesses -ExecutablePath $mongoExePath -ConfigPath $mongoConfigPath) }
function Assert-ServiceImage([object]$Service,[string]$Exe,[string]$Config,[string]$Label) {
    if(-not $Service){return}
    $svc=Get-CimInstance Win32_Service -Filter "Name='$($Service.Name)'" -ErrorAction Stop
    $image=[string]$svc.PathName
    if([string]::IsNullOrWhiteSpace($image) -or $image.IndexOf($Exe,[StringComparison]::OrdinalIgnoreCase) -lt 0){
        throw "$Label Windows service ImagePath does not reference the configured executable; refusing service operation."
    }
    if($Config -and $image.IndexOf($Config,[StringComparison]::OrdinalIgnoreCase) -lt 0){
        throw "$Label Windows service ImagePath does not reference the configured config file; refusing service operation."
    }
    if($Label -eq "Redis" -and -not $Config -and $image -match '\.conf\b'){
        throw "Redis Windows service ImagePath specifies a config file but -RedisConfig was not supplied; refusing to manage an unidentified instance."
    }
}
function Get-RedisTargets { @(Get-RedisTargetProcesses -ExecutablePath $redisExePath -ConfigPath $redisConfigPath) }
function Assert-NoForeignListener([int]$Port,[object[]]$Targets,[string]$Label) {
    $owners=@(Get-TcpListenerOwner -Port $Port);$ids=@($Targets | ForEach-Object {[int]$_.ProcessId})
    $foreign=@($owners | Where-Object {$_ -notin $ids})
    if($foreign.Count -gt 0){throw "$Label port $Port is owned by non-target PID(s): $($foreign -join ','). No process was changed."}
}
function Start-ManagedDatabase {
    param([string]$Label,[string]$Exe,[string]$Config,[int]$Port,[object]$Service,[scriptblock]$GetTargets)
    $targets=@(& $GetTargets)
    Assert-NoForeignListener -Port $Port -Targets $targets -Label $Label
    $processName=if($Label -eq "MongoDB"){"mongod.exe"}else{"redis-server.exe"}
    $knownIds=@($targets | ForEach-Object {[int]$_.ProcessId})
    $sameNameProcesses=@(Get-CimInstance Win32_Process -Filter "Name='$processName'" -ErrorAction SilentlyContinue)
    $unknownInstances=@($sameNameProcesses | Where-Object {[int]$_.ProcessId -notin $knownIds})
    if($unknownInstances.Count -gt 0){
        $unknownIds=@($unknownInstances | ForEach-Object {[int]$_.ProcessId})
        throw "$Label has other unverified process instance(s): PID $($unknownIds -join ','). Refusing to launch a second instance."
    }
    if($targets.Count -eq 0){
        if($Service){
            Assert-ServiceImage -Service $Service -Exe $Exe -Config $Config -Label $Label
            Start-Service -Name $Service.Name
        } elseif($Label -eq "MongoDB"){
            $args='--config "'+$Config+'"'
            Start-Process -FilePath $Exe -ArgumentList $args -WorkingDirectory (Split-Path -Parent $Exe) -WindowStyle Hidden | Out-Null
        } else {
            $args=""
            if($Config){$args='"'+$Config+'"'}
            Start-Process -FilePath $Exe -ArgumentList $args -WorkingDirectory (Split-Path -Parent $Exe) -WindowStyle Hidden | Out-Null
        }
    } else {Write-Host "$Label target process already exists; start skipped."}
    if(-not (Wait-TargetListener -Port $Port -GetTargetProcesses $GetTargets -TimeoutSeconds $WaitSeconds)){
        throw "$Label failed to become ready on port $Port with a matching executable/configuration process. Check its log; no force termination was attempted."
    }
    $now=@(& $GetTargets);$owners=@(Get-TcpListenerOwner -Port $Port);$ids=@($now|ForEach-Object{[int]$_.ProcessId})
    if(@($owners|Where-Object{$_ -in $ids}).Count -eq 0){throw "$Label listener PID does not match the configured target process."}
    Write-Host "$Label ready on 127.0.0.1:$Port; PID(s): $($ids -join ',')."
}
function Stop-ManagedDatabase {
    param([string]$Label,[int]$Port,[object]$Service,[scriptblock]$GetTargets,[string]$Client,[string]$Kind)
    $targets=@(& $GetTargets)
    if($targets.Count -eq 0){
        $owners=@(Get-TcpListenerOwner -Port $Port)
        if($owners.Count -gt 0){throw "$Label port $Port belongs to unknown PID(s): $($owners -join ','); refusing to stop."}
        Write-Host "$Label target instance is already stopped."
        return
    }
    Assert-NoForeignListener -Port $Port -Targets $targets -Label $Label
    $ids=@($targets|ForEach-Object{[int]$_.ProcessId})
    $ownersNow=@(Get-TcpListenerOwner -Port $Port)
    if(@($ownersNow|Where-Object{$_ -in $ids}).Count -eq 0){throw "$Label target process exists but does not own the configured listener on port $Port; refusing shutdown."}
    if($Service){
        Assert-ServiceImage -Service $Service -Exe $(if($Kind -eq "mongo"){$mongoExePath}else{$redisExePath}) -Config $(if($Kind -eq "mongo"){$mongoConfigPath}else{$redisConfigPath}) -Label $Label
        $svcCim=Get-CimInstance Win32_Service -Filter "Name='$($Service.Name)'" -ErrorAction SilentlyContinue
        if($svcCim -and $svcCim.ProcessId -notin $ids){throw "$Label Windows service PID does not match configured executable/config process; refusing stop."}
        Stop-Service -Name $Service.Name
        if(-not (Wait-Service -Name $Service.Name -State "Stopped" -Seconds $WaitSeconds)){throw "$Label Windows service stop timed out."}
    } else {
        if(-not (Test-Path -LiteralPath $Client -PathType Leaf)){throw "$Label graceful shutdown client not found: $Client. No process was terminated."}
        if($Kind -eq "mongo"){
            $eval='db.getSiblingDB("admin").shutdownServer()'
            & $Client "mongodb://127.0.0.1:$Port/admin" --quiet --eval $eval 2>&1 | Out-Null
        } else {
            & $Client -h 127.0.0.1 -p $Port SHUTDOWN 2>&1 | Out-Null
        }
        # A graceful shutdown may close the client socket before it returns; verify process/port below.
    }
    $deadline=(Get-Date).AddSeconds($WaitSeconds)
    do {
        Start-Sleep -Milliseconds 500
        $left=@(& $GetTargets);$owners=@(Get-TcpListenerOwner -Port $Port)
        if($left.Count -eq 0 -and $owners.Count -eq 0){Write-Host "$Label stopped gracefully; previous PID(s): $($ids -join ',').";return}
        if($owners.Count -gt 0 -and @($owners|Where-Object{$_ -notin $ids}).Count -gt 0){throw "$Label port $Port changed owner during shutdown; refusing further action."}
    } while((Get-Date)-lt $deadline)
    throw "$Label did not stop within $WaitSeconds seconds. No force termination was attempted."
}
if($Action -eq "status"){
    & (Join-Path $PSScriptRoot "status_mysql.ps1") -MySqlExe $MySqlExe -MyIni $MyIni
    foreach($x in @(
        [pscustomobject]@{name="mongodb";port=$mongoPort;skip=[bool]$SkipMongo;service=$mongoService;targets=@(Get-MongoTargets);exe=$mongoExePath;config=$mongoConfigPath},
        [pscustomobject]@{name="redis";port=$redisPort;skip=[bool]$SkipRedis;service=$redisService;targets=@(Get-RedisTargets);exe=$redisExePath;config=$redisConfigPath}
    )){
        if($x.skip){[pscustomobject]@{service=$x.name;state="SKIPPED"}|ConvertTo-Json -Compress;continue}
        $owners=@(Get-TcpListenerOwner -Port $x.port);$ids=@($x.targets|ForEach-Object{[int]$_.ProcessId})
        $matched=@($owners|Where-Object{$_ -in $ids}).Count -gt 0
        $state=if($owners.Count -gt 0 -and -not $matched){"PORT_CONFLICT"}elseif($matched -and (Test-TcpPort -Port $x.port)){"RUNNING"}elseif($x.targets.Count -gt 0){"STARTING_OR_FAILED"}elseif($x.service -and $x.service.Status -eq "Running"){"SERVICE_RUNNING_PROCESS_UNVERIFIED"}else{"STOPPED"}
        [pscustomobject]@{service=$x.name;state=$state;port=$x.port;executable=$x.exe;config_file=$x.config;target_process_ids=$ids;listener_process_ids=$owners;tcp_ready=(Test-TcpPort -Port $x.port);windows_service=$(if($x.service){$x.service.Name}else{$null})}|ConvertTo-Json -Compress
    }
    return
}
if($Action -eq "start"){
    & (Join-Path $PSScriptRoot "start_mysql.ps1") -MySqlExe $MySqlExe -MyIni $MyIni
    if(-not $SkipMongo){Start-ManagedDatabase -Label "MongoDB" -Exe $mongoExePath -Config $mongoConfigPath -Port $mongoPort -Service $mongoService -GetTargets { Get-MongoTargets }}
    if(-not $SkipRedis){Start-ManagedDatabase -Label "Redis" -Exe $redisExePath -Config $redisConfigPath -Port $redisPort -Service $redisService -GetTargets { Get-RedisTargets }}
    return
}
if(-not $SkipRedis){Stop-ManagedDatabase -Label "Redis" -Port $redisPort -Service $redisService -GetTargets { Get-RedisTargets } -Client $RedisCliExe -Kind "redis"}
if(-not $SkipMongo){Stop-ManagedDatabase -Label "MongoDB" -Port $mongoPort -Service $mongoService -GetTargets { Get-MongoTargets } -Client $MongoShellExe -Kind "mongo"}
& (Join-Path $PSScriptRoot "stop_mysql.ps1") -MySqlExe $MySqlExe -MyIni $MyIni -LoginPath $MySqlLoginPath
