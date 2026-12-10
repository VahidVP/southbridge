#Requires -Version 5.1
param(
    [switch]$Pair,
    [switch]$NoTray,
    [switch]$Gui
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location (Join-Path $root "desktop")

# Gracefully stop an older Southbridge process, but never kill an unrelated
# process that happens to own one of the bridge ports.
$ports = @(8710, 8711, 8712)
$handled = @{}
foreach ($port in $ports) {
    $owners = @()
    $owners += Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess
    $owners += Get-NetUDPEndpoint -LocalPort $port -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess
    foreach ($ownerId in ($owners | Select-Object -Unique)) {
        if (-not $ownerId -or $handled.ContainsKey([string]$ownerId)) { continue }
        $handled[[string]$ownerId] = $true
        $owner = Get-CimInstance Win32_Process -Filter "ProcessId = $ownerId" -ErrorAction SilentlyContinue
        if (-not $owner) { continue }
        $isSouthbridge = $owner.Name -match '^southbridged(\.exe)?$' -or
            $owner.CommandLine -match '(-m\s+southbridged|southbridged(__main__)?\.py|southbridged\.exe)'
        if (-not $isSouthbridge) {
            throw "Port $port is occupied by PID $ownerId ($($owner.Name)). No process was stopped. Close that application or configure Southbridge to use different ports."
        }

        Write-Host "Requesting graceful shutdown of existing Southbridge daemon (PID $ownerId)..." -ForegroundColor Yellow
        python -m southbridged admin quit-daemon | Out-Null
        Start-Sleep -Milliseconds 1200
        $stillRunning = Get-NetTCPConnection -LocalPort $port -ErrorAction SilentlyContinue |
            Where-Object OwningProcess -eq $ownerId
        if ($stillRunning) {
            throw "Southbridge process $ownerId still owns port $port. Close it from its tray menu and retry."
        }
    }
}

python -m pip install -e ".[dev,tray,windows]" --quiet
if ($LASTEXITCODE -ne 0) { Write-Host "pip install failed" -ForegroundColor Red; exit 1 }

if ($Pair) { python -m southbridged pair }

Write-Host "Starting southbridged daemon (Ctrl+C in this window to stop)..." -ForegroundColor Cyan
$cmdArgs = @("run")
if ($NoTray) { $cmdArgs += "--no-tray" }
if ($Gui) { $cmdArgs += "--gui" }

python -m southbridged @cmdArgs
