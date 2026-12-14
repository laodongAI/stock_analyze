
$ErrorActionPreference = "Stop"

# Resolve project root from the scripts directory.
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$FrontendDir = Join-Path $ProjectRoot "frontend"
$LogDir = Join-Path $ProjectRoot "logs"

$BackendPort = 8000
$FrontendPort = 5173
$WaitSeconds = 45

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

function Stop-PortProcess {
    param([int]$Port)

    Write-Host "Checking port $Port ..." -ForegroundColor Cyan

    $connections = @(
        Get-NetTCPConnection -LocalPort $Port -State Listen `
            -ErrorAction SilentlyContinue
    )

    $processIds = @(
        $connections |
            Select-Object -ExpandProperty OwningProcess -Unique
    )

    foreach ($processId in $processIds) {
        if ($processId -eq 4 -or $processId -eq $PID) {
            throw "Cannot safely stop PID $processId on port $Port."
        }

        $process = Get-CimInstance Win32_Process `
            -Filter "ProcessId = $processId" `
            -ErrorAction SilentlyContinue

        if ($process) {
            Write-Host "Stopping PID $processId : $($process.Name)"
            Stop-Process -Id $processId -Force -ErrorAction Stop
        }
    }

    Start-Sleep -Seconds 2
}

function Wait-TcpPort {
    param(
        [int]$Port,
        [int]$TimeoutSeconds = 45
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)

    while ((Get-Date) -lt $deadline) {
        $client = New-Object System.Net.Sockets.TcpClient

        try {
            $result = $client.BeginConnect(
                "127.0.0.1",
                $Port,
                $null,
                $null
            )

            $connected = $result.AsyncWaitHandle.WaitOne(1000, $false)

            if ($connected -and $client.Connected) {
                $client.EndConnect($result)
                return $true
            }
        }
        catch {
            # Retry until timeout.
        }
        finally {
            $client.Close()
        }

        Start-Sleep -Milliseconds 500
    }

    return $false
}

try {
    Write-Host ""
    Write-Host "===================================="
    Write-Host " Stock Analysis - Restart Services"
    Write-Host "===================================="
    Write-Host "Project: $ProjectRoot"

    if (-not (Test-Path $FrontendDir)) {
        throw "Frontend directory not found: $FrontendDir"
    }

    $pythonCmd = Get-Command python -CommandType Application `
        -ErrorAction Stop | Select-Object -First 1

    $cmdExe = Join-Path $env:SystemRoot "System32\cmd.exe"

    if (-not (Test-Path $cmdExe)) {
        throw "cmd.exe not found."
    }

    # Stop only processes listening on the two service ports.
    Stop-PortProcess -Port $BackendPort
    Stop-PortProcess -Port $FrontendPort

    # Start backend with backend/ as the Python source root.
    $backendPythonRoot = Join-Path $ProjectRoot "backend"
    $previousPythonPath = $env:PYTHONPATH
    if ($previousPythonPath) { $env:PYTHONPATH = "$backendPythonRoot;$previousPythonPath" }
    else { $env:PYTHONPATH = $backendPythonRoot }

    Write-Host ""
    Write-Host "Starting backend..." -ForegroundColor Cyan

    $backendOut = Join-Path $LogDir "backend.out.log"
    $backendErr = Join-Path $LogDir "backend.err.log"

    $backendProcess = Start-Process `
        -FilePath $pythonCmd.Source `
        -ArgumentList @(
            "-m",
            "uvicorn",
            "server.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            "$BackendPort"
        ) `
        -WorkingDirectory $ProjectRoot `
        -RedirectStandardOutput $backendOut `
        -RedirectStandardError $backendErr `
        -WindowStyle Hidden `
        -PassThru

    # Restore the caller environment; the child process already inherited PYTHONPATH.
    $env:PYTHONPATH = $previousPythonPath

    if (-not (Wait-TcpPort -Port $BackendPort -TimeoutSeconds $WaitSeconds)) {
        throw "Backend did not start. Check logs/backend.err.log"
    }

    Write-Host "Backend started. PID: $($backendProcess.Id)" `
        -ForegroundColor Green

    # Start frontend in Vite development mode.
    Write-Host ""
    Write-Host "Starting frontend..." -ForegroundColor Cyan

    $frontendOut = Join-Path $LogDir "frontend.out.log"
    $frontendErr = Join-Path $LogDir "frontend.err.log"

    $frontendProcess = Start-Process `
        -FilePath $cmdExe `
        -ArgumentList '/c "npm run dev -- --host 127.0.0.1"' `
        -WorkingDirectory $FrontendDir `
        -RedirectStandardOutput $frontendOut `
        -RedirectStandardError $frontendErr `
        -WindowStyle Hidden `
        -PassThru

    if (-not (Wait-TcpPort -Port $FrontendPort -TimeoutSeconds $WaitSeconds)) {
        throw "Frontend did not start. Check logs/frontend.err.log"
    }

    Write-Host "Frontend started. PID: $($frontendProcess.Id)" `
        -ForegroundColor Green

    Write-Host ""
    Write-Host "===================================="
    Write-Host " Services are running"
    Write-Host "===================================="
    Write-Host "Frontend: http://localhost:5173"
    Write-Host "Backend:  http://localhost:8000"
    Write-Host "API docs: http://localhost:8000/docs"
    Write-Host ""
    Write-Host "Logs: $LogDir"
    Write-Host "===================================="
}
catch {
    Write-Host ""
    Write-Host "RESTART FAILED: $($_.Exception.Message)" `
        -ForegroundColor Red

    Write-Host "Please inspect these log files:"
    Write-Host (Join-Path $LogDir "backend.err.log")
    Write-Host (Join-Path $LogDir "frontend.err.log")

    exit 1
}
