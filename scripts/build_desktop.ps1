# Build the standalone Windows desktop distribution and Inno Setup installer under export\.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$desktopDir = Join-Path $root "desktop"
$exportDir = Join-Path $root "export"
$workDir = Join-Path $env:TEMP "southbridge-pyinstaller-work"

New-Item -ItemType Directory -Force -Path $exportDir | Out-Null
Set-Location $desktopDir

# 1. Compile native DirectShow virtual camera DLLs (x64 + x86) if not skipped/compiler available.
$camOut = Join-Path $desktopDir "bin\cam"
New-Item -ItemType Directory -Force -Path $camOut | Out-Null
$llvmBin = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\MartinStorsjo.LLVM-MinGW.UCRT*\llvm-mingw-*\bin" -ErrorAction SilentlyContinue |
    Select-Object -First 1 -ExpandProperty FullName
if ($llvmBin) {
    $cpp = Join-Path $desktopDir "native_cam\SouthbridgeCam.cpp"
    $def = Join-Path $desktopDir "native_cam\SouthbridgeCam.def"
    & (Join-Path $llvmBin "x86_64-w64-mingw32-clang++.exe") -std=c++17 -O2 -shared -static-libgcc -static-libstdc++ "-Wl,--kill-at" $cpp $def -o (Join-Path $camOut "SouthbridgeCam64.dll") -lstrmiids -lole32 -loleaut32 -luuid -ladvapi32
    if ($LASTEXITCODE -ne 0) { throw "64-bit SouthbridgeCam compile failed" }
    & (Join-Path $llvmBin "i686-w64-mingw32-clang++.exe") -std=c++17 -O2 -shared -static-libgcc -static-libstdc++ "-Wl,--kill-at" $cpp $def -o (Join-Path $camOut "SouthbridgeCam32.dll") -lstrmiids -lole32 -loleaut32 -luuid -ladvapi32
    if ($LASTEXITCODE -ne 0) { throw "32-bit SouthbridgeCam compile failed" }
} elseif (-not ((Test-Path (Join-Path $camOut "SouthbridgeCam64.dll")) -and (Test-Path (Join-Path $camOut "SouthbridgeCam32.dll")))) {
    throw "LLVM-MinGW not found and prebuilt SouthbridgeCam64/32.dll missing in $camOut"
}

# 2. Verify self-contained SensorHost and minimal ADB exist.
if (-not (Test-Path (Join-Path $desktopDir "bin\Southbridge.SensorHost.exe"))) {
    throw "Self-contained desktop\bin\Southbridge.SensorHost.exe missing. Publish Southbridge.SensorHost first."
}
if (-not (Test-Path (Join-Path $desktopDir "bin\adb\adb.exe"))) {
    throw "Bundled desktop\bin\adb\adb.exe missing."
}

# 3. Install dependencies and build PyInstaller onedir bundle.
python -m pip install -e ".[dev,tray,windows]" pyinstaller --quiet
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

python -m PyInstaller southbridged.spec --noconfirm --clean --distpath (Join-Path $desktopDir "dist") --workpath $workDir
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }

$onedirExe = Join-Path $desktopDir "dist\southbridged\southbridged.exe"
if (-not (Test-Path $onedirExe)) { throw "onedir exe not produced at $onedirExe" }

# 4. Build single-file Inno Setup installer in export\SouthbridgeSetup.exe.
$iscc = @(
    (Get-Command ISCC.exe -ErrorAction SilentlyContinue).Source,
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup 6 (ISCC.exe) not found." }

& $iscc (Join-Path $root "scripts\SouthbridgeSetup.iss")
if ($LASTEXITCODE -ne 0) { throw "Inno Setup compilation failed" }

$setupExe = Join-Path $exportDir "SouthbridgeSetup.exe"
if (-not (Test-Path $setupExe)) { throw "Installer not produced at $setupExe" }
$size = [math]::Round((Get-Item $setupExe).Length / 1MB, 1)
Write-Host "Built $setupExe ($size MB)" -ForegroundColor Green
