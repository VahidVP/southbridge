# Compatibility entry point for the run path used by older Southbridge builds.
param(
    [switch]$Pair,
    [switch]$NoTray,
    [switch]$Gui
)

$ErrorActionPreference = "Stop"
$runner = Join-Path $PSScriptRoot "..\run_daemon.ps1"
& $runner @PSBoundParameters
exit $LASTEXITCODE
