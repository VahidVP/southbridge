# Download Android cmdline-tools + Gradle for Southbridge Android build
$ErrorActionPreference = "Stop"

$toolsRoot = Join-Path $env:LOCALAPPDATA "southbridge-tools"
New-Item -ItemType Directory -Force -Path $toolsRoot | Out-Null

function Get-File($url, $dest) {
    if (Test-Path $dest) {
        Write-Host "already have $dest"
        return
    }
    Write-Host "downloading $url -> $dest"
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $url -OutFile $dest -UseBasicParsing
}

# --- Android cmdline-tools ---
$sdkRoot = Join-Path $env:LOCALAPPDATA "Android\Sdk"
$cmdlineZip = Join-Path $toolsRoot "cmdline-tools.zip"
Get-File "https://dl.google.com/android/repository/commandlinetools-win-11076708_latest.zip" $cmdlineZip

$extractTmp = Join-Path $toolsRoot "cmdline-tools-extract"
if (Test-Path $extractTmp) { Remove-Item $extractTmp -Recurse -Force }
Expand-Archive -Path $cmdlineZip -DestinationPath $extractTmp -Force

$latest = Join-Path $sdkRoot "cmdline-tools\latest"
if (Test-Path $latest) { Remove-Item $latest -Recurse -Force }
New-Item -ItemType Directory -Force -Path (Join-Path $sdkRoot "cmdline-tools") | Out-Null
# zip contains a top-level "cmdline-tools" folder
$inner = Join-Path $extractTmp "cmdline-tools"
if (-not (Test-Path $inner)) {
    # fallback: take the single child dir
    $inner = Get-ChildItem $extractTmp -Directory | Select-Object -First 1 -ExpandProperty FullName
}
Move-Item -Path $inner -Destination $latest
Write-Host "cmdline-tools at $latest"

$sdkmanager = Join-Path $latest "bin\sdkmanager.bat"
if (-not (Test-Path $sdkmanager)) {
    # Windows may need .bat wrapper — also check for sdkmanager.bat vs sdkmanager
    Write-Host "sdkmanager listing:"; Get-ChildItem (Join-Path $latest "bin") | ForEach-Object { $_.Name }
    throw "sdkmanager not found"
}

# --- Gradle 8.9 ---
$gradleVer = "8.9"
$gradleZip = Join-Path $toolsRoot "gradle-$gradleVer-bin.zip"
Get-File "https://services.gradle.org/distributions/gradle-$gradleVer-bin.zip" $gradleZip
$gradleHome = Join-Path $toolsRoot "gradle-$gradleVer"
if (-not (Test-Path (Join-Path $gradleHome "bin\gradle.bat"))) {
    $gTmp = Join-Path $toolsRoot "gradle-extract"
    if (Test-Path $gTmp) { Remove-Item $gTmp -Recurse -Force }
    Expand-Archive -Path $gradleZip -DestinationPath $gTmp -Force
    $innerG = Get-ChildItem $gTmp -Directory | Select-Object -First 1 -ExpandProperty FullName
    if (Test-Path $gradleHome) { Remove-Item $gradleHome -Recurse -Force }
    Move-Item -Path $innerG -Destination $gradleHome
}
$gradleBat = Join-Path $gradleHome "bin\gradle.bat"
if (-not (Test-Path $gradleBat)) { throw "gradle not found at $gradleBat" }
Write-Host "gradle at $gradleBat"

# Write env file for later steps
@"
SDKROOT=$sdkRoot
SDKMANAGER=$sdkmanager
GRADLE_HOME=$gradleHome
GRADLE_BIN=$gradleBat
"@ | Set-Content -Path (Join-Path $toolsRoot "env.txt") -Encoding UTF8

Write-Host "DONE tools setup"