# Install the Southbridge app on a connected Android device (no Android Studio needed).
# Prereq: phone plugged via USB with USB debugging enabled (or adb over Wi-Fi).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$sdk = Join-Path $env:LOCALAPPDATA "Android\Sdk"
$adb = Join-Path $sdk "platform-tools\adb.exe"
if (-not (Test-Path $adb)) {
    $adb = Join-Path $env:LOCALAPPDATA "scrcpy\adb.exe"
}
if (-not (Test-Path $adb)) {
    throw "adb not found - run scripts\setup_android_tools.ps1 first"
}

$exportApk = Join-Path $root "export\Southbridge.apk"
$builtApk = Join-Path $root "android\app\build\outputs\apk\debug\app-debug.apk"
if (-not (Test-Path $exportApk) -and -not (Test-Path $builtApk)) {
    Write-Host "Building app-debug.apk..." -ForegroundColor Cyan
    $env:JAVA_HOME = "C:\Program Files\Eclipse Adoptium\jdk-17.0.20.101-hotspot"
    Push-Location (Join-Path $root "android")
    .\gradlew assembleDebug
    Pop-Location
}
New-Item -ItemType Directory -Force -Path (Join-Path $root "export") | Out-Null
if (Test-Path $builtApk) {
    Copy-Item -Force $builtApk $exportApk
}
$apk = $exportApk

Write-Host "Checking connected devices..." -ForegroundColor Cyan
$devLines = & $adb devices | Select-String -Pattern "\s+device$"
if (-not $devLines) { throw "No connected devices found" }
$target = ($devLines[0] -split "\s+")[0].Trim()
Write-Host "Targeting device: $target" -ForegroundColor Green
Write-Host "Installing Southbridge APK..." -ForegroundColor Cyan
& $adb -s $target install -r $apk
if ($LASTEXITCODE -ne 0) { throw "adb install failed" }
& $adb -s $target shell am start -n com.southbridge.phone/.MainActivity
Write-Host "Southbridge installed and launched." -ForegroundColor Green
Write-Host "Logs: adb logcat -s ControlSession:* NsdPeerManager:* UdpStreamer:* BridgeService:*"
