# Set up a complete Android emulator WITHOUT Android Studio:
#   sdkmanager -> system image + emulator, avdmanager -> AVD, then boot it.
# Run: powershell -ExecutionPolicy Bypass -File scripts\setup_emulator.ps1
$ErrorActionPreference = "Stop"
$toolsRoot = Join-Path $env:LOCALAPPDATA "southbridge-tools"
$sdk = Join-Path $env:LOCALAPPDATA "Android\Sdk"
$envFile = Join-Path $toolsRoot "env.txt"

if (-not $env:JAVA_HOME -or -not (Test-Path (Join-Path $env:JAVA_HOME "bin\java.exe"))) {
    $env:JAVA_HOME = "C:\Program Files\Eclipse Adoptium\jdk-17.0.20.101-hotspot"
}
$env:Path = "$env:JAVA_HOME\bin;$env:Path"

# Reuse paths recorded by setup_android_tools.ps1 when present.
$sdkmanager = Join-Path $sdk "cmdline-tools\latest\bin\sdkmanager.bat"
$avdmanager = Join-Path $sdk "cmdline-tools\latest\bin\avdmanager.bat"
if (-not (Test-Path $sdkmanager)) { throw "sdkmanager not found - run scripts\setup_android_tools.ps1 first" }

$image = "system-images;android-35;google_apis;x86_64"
$avdName = "Southbridge_API35"

Write-Host "[1/4] Installing emulator + platform-tools + system image (~1.5 GB, one time)..." -ForegroundColor Cyan
& $sdkmanager --licenses | Out-Null
& $sdkmanager "emulator" "platform-tools" $image
if ($LASTEXITCODE -ne 0) { throw "sdkmanager failed" }

$emulator = Join-Path $sdk "emulator\emulator.exe"
if (-not (Test-Path $emulator)) { throw "emulator not installed" }

$exists = & $avdmanager list avd -c 2>$null
if ($avdName -notin @($exists -split "`n" | ForEach-Object { $_.Trim() })) {
    Write-Host "[2/4] Creating AVD '$avdName'..." -ForegroundColor Cyan
    "no" | & $avdmanager create avd -n $avdName -k $image --force
    if ($LASTEXITCODE -ne 0) { throw "avdmanager failed" }
} else {
    Write-Host "[2/4] AVD already exists." 
}

Write-Host "[3/4] Booting emulator (first boot ~1-2 min)..." -ForegroundColor Cyan
Start-Process -FilePath $emulator -ArgumentList "-avd", $avdName, "-netdelay", "none", "-netspeed", "full"

Write-Host "[4/4] Waiting for adb + installing Southbridge..." -ForegroundColor Cyan
$adb = Join-Path $sdk "platform-tools\adb.exe"
if (-not (Test-Path $adb)) { $adb = Join-Path $env:LOCALAPPDATA "scrcpy\adb.exe" }
& $adb wait-for-device

$deadline = (Get-Date).AddMinutes(4)
do {
    Start-Sleep -Seconds 3
    $booted = (& $adb shell getprop sys.boot_completed 2>$null | Out-String).Trim()
} until ($booted -eq "1" -or (Get-Date) -gt $deadline)

& $adb install -r (Join-Path (Split-Path -Parent $PSScriptRoot) "android\app\build\outputs\apk\debug\app-debug.apk")
& $adb shell am start -n com.southbridge.phone/.MainActivity
Write-Host "Emulator running with Southbridge installed." -ForegroundColor Green
Write-Host "Tip: the emulator is a normal window - put it beside VS Code."
Write-Host "Logs: adb logcat -s ControlSession:* BridgeService:*"
