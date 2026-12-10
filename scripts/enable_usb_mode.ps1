# Enable USB Mode for Southbridge via ADB reverse port forwarding.
# Prerequisite: Phone connected to PC via USB with USB Debugging enabled in Developer Options.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

$adb = Join-Path $env:LOCALAPPDATA "Android\Sdk\platform-tools\adb.exe"
if (-not (Test-Path $adb)) {
    $adb = Join-Path $env:LOCALAPPDATA "scrcpy\adb.exe"
}
if (-not (Test-Path $adb)) {
    $adbCmd = Get-Command adb.exe -ErrorAction SilentlyContinue
    if ($adbCmd) { $adb = $adbCmd.Source }
}
if (-not (Test-Path $adb)) {
    throw "adb.exe not found! Please ensure Android SDK platform-tools or scrcpy is installed."
}

Write-Host "Checking for connected Android devices via USB..." -ForegroundColor Cyan
$devices = & $adb devices | Select-String -Pattern "\s+device$"
if (-not $devices) {
    Write-Host "No Android devices detected with USB Debugging authorized." -ForegroundColor Yellow
    Write-Host "Please ensure:" -ForegroundColor Yellow
    Write-Host "  1. Phone is plugged into PC via USB cable."
    Write-Host "  2. Developer Options -> USB Debugging is ON."
    Write-Host "  3. Approve the 'Allow USB debugging?' dialog on your phone screen if prompted."
    exit 1
}

$target = ($devices[0] -split "\s+")[0].Trim()
Write-Host "Found device: $target" -ForegroundColor Green

Write-Host "Reversing port 8715 -> 8710 (Southbridge Control & Media Stream)..." -ForegroundColor Cyan
& $adb -s $target reverse tcp:8715 tcp:8710
if ($LASTEXITCODE -ne 0) {
    throw "Failed to configure adb reverse port forwarding."
}

Write-Host "==========================================================" -ForegroundColor Green
Write-Host "  USB Mode is now ACTIVE on port 8710 (0ms Latency)!" -ForegroundColor Green
Write-Host "==========================================================" -ForegroundColor Green
Write-Host "Now on your phone:" -ForegroundColor White
Write-Host "  Open Southbridge app -> Tap 'Connect via USB (0ms Latency)'" -ForegroundColor White
Write-Host "Enjoy zero-latency webcam and microphone streaming!" -ForegroundColor Green
