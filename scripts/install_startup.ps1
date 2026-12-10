# Install southbridged to start automatically on Windows login (Startup folder shortcut).
# Run once:  powershell -ExecutionPolicy Bypass -File scripts\install_startup.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$desktopDir = Join-Path $root "desktop"

$installedExe = Join-Path $env:ProgramFiles "Southbridge\southbridged.exe"
$distExe = Join-Path $desktopDir "dist\southbridged\southbridged.exe"
$exportExe = Join-Path $root "export\southbridged.exe"
$exe = @($installedExe, $distExe, $exportExe) | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($exe) {
    $target = $exe
    $args = "--tray-only"
    Write-Host "Using packaged exe: $exe"
} else {
    # Fall back to running from source with pythonw (no console window).
    $pythonwCmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    $pythonw = if ($pythonwCmd) { $pythonwCmd.Source } else { $null }
    if (-not $pythonw) { throw "pythonw.exe not found on PATH and no packaged southbridged.exe - run scripts\build_desktop.ps1 first." }
    $target = $pythonw
    $args = "-m southbridged run --tray-only"
    Write-Host "Using pythonw from source (run scripts\build_desktop.ps1 for a standalone installer)"
}

$startup = [Environment]::GetFolderPath("Startup")
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut((Join-Path $startup "Southbridge Daemon.lnk"))
$link.TargetPath = $target
$link.Arguments = $args
$link.WorkingDirectory = $desktopDir
$link.WindowStyle = 7   # minimised
$link.Description = "Southbridge virtual motherboard daemon"
$link.Save()

Write-Host "Startup shortcut created: $startup\Southbridge Daemon.lnk" -ForegroundColor Green
Write-Host "Remove it manually from shell:startup to uninstall autostart."

# CPU temperature only answers to an elevated process: install the sensor agent
# (this raises a single UAC prompt, and never again).
$sensorTask = Join-Path $root "scripts\install_sensor_task.ps1"
if (Test-Path $sensorTask) {
    Write-Host "Installing the elevated CPU temperature sensor agent (approve the UAC prompt once)..." -ForegroundColor Yellow
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $sensorTask
    $outFile = Join-Path $env:APPDATA "southbridge\sensor.json"
    $deadline = (Get-Date).AddSeconds(25)
    $reading = $null
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
        if (Test-Path $outFile) {
            try {
                $reading = Get-Content $outFile -Raw -Encoding UTF8 | ConvertFrom-Json
                if ($reading.ts -and (([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() - $reading.ts) -lt 20000)) { break }
            } catch { $reading = $null }
        }
    }
    if ($reading -and $reading.cpuTemperature -gt 0) {
        Write-Host "CPU temperature sensor agent ready: $($reading.cpuTemperature) C" -ForegroundColor Green
    } else {
        Write-Host "CPU temperature agent not publishing yet - run scripts\install_sensor_task.ps1 and approve UAC." -ForegroundColor Yellow
    }
}

