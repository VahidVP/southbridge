# Package the southbridged daemon into a standalone Windows exe (PyInstaller) under export\.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$desktopDir = Join-Path $root "desktop"
$exportDir = Join-Path $root "export"
$workDir = Join-Path $env:TEMP "southbridge-pyinstaller-work"

New-Item -ItemType Directory -Force -Path $exportDir | Out-Null
Set-Location $desktopDir

python -m pip install -e ".[dev,tray,windows]" pyinstaller --quiet
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

python -m PyInstaller southbridged.spec --noconfirm --clean --distpath $exportDir --workpath $workDir
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }

$exe = Join-Path $exportDir "southbridged.exe"
if (-not (Test-Path $exe)) { throw "exe not produced at $exe" }
$size = [math]::Round((Get-Item $exe).Length / 1MB, 1)
Write-Host "Built $exe ($size MB)" -ForegroundColor Green
Write-Host "Next: powershell -ExecutionPolicy Bypass -File ..\scripts\install_startup.ps1"
