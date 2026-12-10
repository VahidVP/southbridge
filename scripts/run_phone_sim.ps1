#Requires -Version 5.1
param(
    [string]$HostAddr = "",
    [int]$Port = 8710,
    [switch]$Discover,
    [switch]$Prompt,
    [string]$PairCode = ""
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location (Join-Path $root "desktop")

python -m pip install -e ".[dev]" --quiet
if ($LASTEXITCODE -ne 0) { Write-Host "pip install failed" -ForegroundColor Red; exit 1 }

$simArgs = @()
if ($HostAddr) { $simArgs += @("--host", $HostAddr) } else { $simArgs += @("--discover") }
if ($Port) { $simArgs += @("--port", "$Port") }
if ($Prompt) { $simArgs += @("--biometric", "prompt") }
if ($PairCode) { $simArgs += @("--pair-code", $PairCode) }

Write-Host "Starting phone simulator…" -ForegroundColor Cyan
python -m phone_sim @simArgs
