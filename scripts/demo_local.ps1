#Requires -Version 5.1
# One-shot local demo: starts the daemon, connects the phone simulator,
# triggers a biometric challenge, then prints results.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location (Join-Path $root "desktop")

python -m pip install -e ".[dev]" --quiet
if ($LASTEXITCODE -ne 0) { exit 1 }

Write-Host "[1/4] pairing PSK…" -ForegroundColor Cyan
python -m southbridged pair | Out-Null

Write-Host "[2/4] starting daemon…" -ForegroundColor Cyan
$daemon = Start-Process -FilePath "python" -ArgumentList "-m","southbridged","run" `
    -WorkingDirectory (Get-Location) -PassThru -WindowStyle Hidden
Start-Sleep -Seconds 3

try {
    Write-Host "[3/4] starting phone simulator (6 s window)…" -ForegroundColor Cyan
    $sim = Start-Process -FilePath "python" -ArgumentList `
        "-m","phone_sim","--host","127.0.0.1","--duration","6","--rate","100","--no-hud","-v" `
        -WorkingDirectory (Get-Location) -PassThru -NoNewWindow -RedirectStandardOutput "sim_out.log" -RedirectStandardError "sim_err.log"
    Start-Sleep -Seconds 2

    Write-Host "[4/4] triggering biometric auth…" -ForegroundColor Cyan
    $auth = python -m southbridged auth 2>&1 | Out-String
    Write-Host "auth result: $($auth.Trim())" -ForegroundColor Green

    Start-Sleep -Seconds 4
    Write-Host "— daemon status —" -ForegroundColor Cyan
    python -m southbridged status
    Write-Host "— simulator log tail —" -ForegroundColor Cyan
    if (Test-Path sim_err.log) { Get-Content sim_err.log -Tail 25 }
    if (Test-Path sim_out.log) { Get-Content sim_out.log -Tail 15 }
} finally {
    if ($sim -and -not $sim.HasExited) { Stop-Process -Id $sim.Id -Force -ErrorAction SilentlyContinue }
    if ($daemon -and -not $daemon.HasExited) { Stop-Process -Id $daemon.Id -Force -ErrorAction SilentlyContinue }
    Remove-Item sim_out.log, sim_err.log -ErrorAction SilentlyContinue
}
Write-Host "demo complete." -ForegroundColor Green
