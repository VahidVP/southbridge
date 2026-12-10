# ==============================================================================
# Southbridge Biometric Guard: Real-World Scenario Demo
# ==============================================================================
# This script demonstrates using your phone's hardware biometric sensor (fingerprint/face)
# to authorize a protected action on your PC (e.g. unlocking passwords, sudo-style elevation,
# or granting access to private files).
# ==============================================================================

param(
    [string]$ActionName = "Access Secret Vault"
)

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "  SOUTHBRIDGE BIOMETRIC GUARD: $ActionName" -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "[PC] Challenge dispatched to phone..." -ForegroundColor Yellow
Write-Host "[!] Please place your finger on your phone's sensor to authorize." -ForegroundColor Yellow
Write-Host ""

$authOutput = python -m southbridged admin auth

if ($authOutput -match "success") {
    Write-Host ""
    Write-Host "[+] BIOMETRIC AUTHENTICATED!" -ForegroundColor Green
    Write-Host "[+] Cryptographic signature verified by PC daemon via Android Keystore." -ForegroundColor Green
    Write-Host "[+] Access Granted to: $ActionName" -ForegroundColor Green
    Write-Host ""
    Write-Host "--- [DECRYPTED VAULT PAYLOAD] ---" -ForegroundColor Magenta
    Write-Host "API_KEY=sb_live_948f20384a0d9b4c7e21a" -ForegroundColor Gray
    Write-Host "SSH_PASS=super-secure-production-secret" -ForegroundColor Gray
    Write-Host "STATUS=AUTHENTICATED_SESSION_ACTIVE" -ForegroundColor Gray
    Write-Host "---------------------------------" -ForegroundColor Magenta
} elseif ($authOutput -match "no-session") {
    Write-Host "[-] Error: No phone currently connected to Southbridge desktop daemon." -ForegroundColor Red
} else {
    Write-Host ""
    Write-Host "[-] ACCESS DENIED: Biometric verification failed or was canceled ($authOutput)." -ForegroundColor Red
}
