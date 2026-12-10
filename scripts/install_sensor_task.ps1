# One-time setup for CPU temperature: an elevated sensor agent.
#
# The PawnIO/LibreHardwareMonitor sensor driver only answers to an elevated
# process, while southbridged runs unprivileged. This script (the single UAC
# prompt you will ever see for this) registers a scheduled task that starts a
# hidden elevated loop at logon; it publishes %APPDATA%\southbridge\sensor.json
# every 2 seconds and the daemon simply reads that file.
#
# Run once:  powershell -ExecutionPolicy Bypass -File scripts\install_sensor_task.ps1
$ErrorActionPreference = "Stop"

$taskName = "SouthbridgeSensorAgent"
$appDir = Join-Path $env:APPDATA "southbridge"
$outFile = Join-Path $appDir "sensor.json"
$agentPath = Join-Path $appDir "sensor_agent.ps1"
$helperDest = Join-Path $appDir "sensor_host"
$helperName = "Southbridge.SensorHost.dll"

function Test-Administrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not (Test-Administrator)) {
    Write-Host "Requesting elevation (one-time)..." -ForegroundColor Yellow
    $arguments = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"")
    Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList $arguments | Out-Null
    exit 0
}

New-Item -ItemType Directory -Path $appDir -Force | Out-Null

# 1. Stage the sensor host payload somewhere stable (the packaged exe keeps its
#    copy inside a throw-away temp extraction directory, so copy it out once).
$root = Split-Path -Parent $PSScriptRoot
$sourceDir = $null
foreach ($candidate in @((Join-Path $root "desktop\sensor_host\publish"), $helperDest)) {
    if (Test-Path (Join-Path $candidate $helperName)) {
        $sourceDir = $candidate
        break
    }
}
if (-not $sourceDir) {
    throw "$helperName not found. Run this script from the Southbridge repository (desktop\sensor_host\publish)."
}
if (-not (Test-Path (Join-Path $helperDest $helperName)) -or $sourceDir -ne $helperDest) {
    New-Item -ItemType Directory -Path $helperDest -Force | Out-Null
    Copy-Item -Path (Join-Path $sourceDir "*") -Destination $helperDest -Recurse -Force
}
$helperPath = Join-Path $helperDest $helperName

# 2. Resolve dotnet (the sensor host is a .NET 8 app).
$dotnet = (Get-Command "dotnet.exe" -ErrorAction SilentlyContinue).Source
if (-not $dotnet) {
    $dotnet = Join-Path $env:ProgramFiles "dotnet\dotnet.exe"
}
if (-not (Test-Path $dotnet)) {
    throw ".NET runtime not found (expected $dotnet). Install the .NET 8 desktop runtime."
}

# 3. Write the hidden agent loop.
$agent = @"
`$OutFile = '$outFile'
`$Dotnet  = '$dotnet'
`$Helper  = '$helperPath'

function Publish(`$temperature, [string]`$errorText) {
    `$payload = @{ cpuTemperature = `$temperature; error = `$errorText; ts = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() } |
        ConvertTo-Json -Compress
    `$tmp = `$OutFile + '.tmp'
    [System.IO.File]::WriteAllText(`$tmp, `$payload, [System.Text.UTF8Encoding]::new(`$false))
    Move-Item -LiteralPath `$tmp -Destination `$OutFile -Force
}

while (`$true) {
    if (-not (Test-Path -LiteralPath `$Helper)) {
        Publish 0 "sensor host missing: `$Helper"
    }
    elseif (-not (Test-Path -LiteralPath `$Dotnet)) {
        Publish 0 ".NET runtime not found: `$Dotnet"
    }
    else {
        try {
            `$lines = @(& `$Dotnet `$Helper 2>&1 | ForEach-Object { `$_.ToString() })
            `$line = `$lines | Where-Object { `$_.Contains('{') } | Select-Object -Last 1
            `$result = `$null
            if (`$line) { try { `$result = `$line | ConvertFrom-Json } catch { `$result = `$null } }
            if (`$result -and `$null -ne `$result.cpuTemperature) {
                Publish ([double]`$result.cpuTemperature) `$null
            }
            elseif (`$result -and `$result.error) {
                Publish 0 ([string]`$result.error)
            }
            else {
                Publish 0 "sensor host returned no data"
            }
        }
        catch {
            Publish 0 ("sensor host failed: " + `$_.Exception.Message)
        }
    }
    Start-Sleep -Seconds 2
}
"@
Set-Content -Path $agentPath -Value $agent -Encoding UTF8

# 4. Register the task: elevated, silent, at logon, restartable on demand.
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$agentPath`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Hidden -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Force | Out-Null

Start-ScheduledTask -TaskName $taskName

# 5. Verify a reading arrives.
$deadline = (Get-Date).AddSeconds(20)
$reading = $null
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
    if (Test-Path $outFile) {
        try {
            $reading = Get-Content $outFile -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($reading.ts -and (([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() - $reading.ts) -lt 15000)) { break }
        } catch { $reading = $null }
    }
}

if ($reading -and $reading.cpuTemperature -gt 0) {
    Write-Host "CPU temperature agent ready: $($reading.cpuTemperature) C (task '$taskName')" -ForegroundColor Green
} elseif ($reading -and $reading.error) {
    Write-Host "Agent is running but reported: $($reading.error)" -ForegroundColor Yellow
    Write-Host "Output: $outFile" -ForegroundColor Yellow
} else {
    Write-Host "Agent did not publish $outFile yet; check Task Scheduler for '$taskName'." -ForegroundColor Red
    exit 1
}
