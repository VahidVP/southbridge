# Southbridge — Virtual Motherboard Peripheral Engine

Local-first Android ↔ PC peripheral bridge. See **[DOCS.md](DOCS.md)** for architecture, wire protocol, status and roadmap.

## Layout

| Path | What |
|------|------|
| `DOCS.md` | Single source of truth (protocol, status, roadmap) |
| `protocol/` | Shared cross-language test vectors |
| `desktop/` | Python daemon `southbridged` (tray, mDNS, UDP/TCP, plugins) |
| `android/` | Kotlin + Jetpack Compose app (FGS, sensors, biometrics) |

## Quick start — desktop daemon

```powershell
cd desktop
python -m pip install -e ".[dev,tray,windows]"
python -m southbridged pair        # pairing code + PSK (routes to a running daemon)
python -m southbridged run         # daemon + tray (per-module checkmarks)
python -m southbridged status      # from another shell
python -m southbridged auth        # trigger phone biometric
python -m southbridged admin latency   # E2E round-trip probe (ms)
python -m southbridged admin "toggle air_mouse off"
python -m pytest                   # tests (34)
python -m ruff check southbridged phone_sim tests gen_vectors.py
```

On Windows, build the standalone tray app with `powershell -ExecutionPolicy Bypass -File .\scripts\build_desktop.ps1`. The dashboard opens from the tray icon. GPS and Light are no longer shown as settings in either app; shared settings require an active phone–PC connection.

### Pairing (6-digit wizard)

```powershell
python -m southbridged pair                 # prints e.g. "pairing code: 123456"
python -m phone_sim --pair-code 123456      # simulator pairs and stores the PSK
# On the phone: enter the same 6-digit code in the Pairing card → Pair
```
The code is single-use and rate-limited (5 wrong tries invalidates it). The PSK is
never sent in the clear — it is wrapped with HKDF(pair_code) inside WELCOME.

## Quick start — phone simulator (no real phone needed)

Runs the Android-side client as a desktop process (mDNS discovery, biometric challenge, IMU UDP):

```powershell
# one-shot E2E demo (pair + daemon + sim + auth + status)
.\scripts\demo_local.ps1

# or manually:
python -m phone_sim --discover          # auto-find daemon on LAN
python -m phone_sim --port 8710 --duration 10 --rate 100
```

## Quick start — Android

Toolchain (already installed on this machine): JDK 17, Android SDK 35, Gradle 8.9.

```powershell
cd android
$env:JAVA_HOME = "C:\Program Files\Eclipse Adoptium\jdk-17.0.20.101-hotspot"
.\gradlew assembleDebug              # → app\build\outputs\apk\debug\app-debug.apk  (~28 MB, fast builds)
.\gradlew assembleRelease            # → app-release-unsigned.apk (R8, ~3.2 MB)
.\gradlew :app:testDebugUnitTest     # unit tests (shared protocol vectors incl. pairing key)
```

### Install & run without Android Studio

```powershell
.\scripts\install_apk.ps1      # adb install + launch on a plugged-in phone
.\scripts\setup_emulator.ps1   # OR install a full emulator via cmdline-tools only
```

On first launch grant permissions and exclude the app from battery optimisation.

Toolchain bootstrap (JDK paths, SDK, Gradle): `.\scripts\setup_android_tools.ps1`.

### See it live from VS Code

- Open the repo folder in VS Code → open a terminal (Ctrl+`) → run the commands above.
- Install the **Gradle for Java** + **Kotlin** extensions for build/test UI.
- Watch phone logs live: `& "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe" logcat -s ControlSession:* BridgeService:* NsdPeerManager:*`
- The emulator (from `setup_emulator.ps1`) or your phone screen (via `scrcpy`) sits in its own window beside VS Code.

## Requirements

- Phone + PC on the same LAN (no internet needed).
- Desktop: Python 3.11+, optional `pystray`+`pillow` for tray icon.
- Linux virtual devices: `uinput`, `v4l2loopback`, and `pactl` (virtual mic) as needed.
- Windows: the packaged build includes the Python audio/video bridge. A system-visible microphone still needs the VB-Audio Cable driver (select **CABLE Output** as the input in Windows Sound settings). A system-visible camera needs OBS Virtual Camera installed and registered once; Southbridge feeds that device while the camera module is on. The setup guidance is in `DOCS.md`.
- Windows CPU temperature is read by the bundled sensor host (Intel DTS through the installed PawnIO driver) and published by the `SouthbridgeSensorAgent` scheduled task; when no reading is available Southbridge shows `N/A` rather than estimating a temperature from usage. AMD Radeon and NVIDIA GPU readings use their hardware sensor APIs.
- Windows *Second Monitor* mirrors a PC display on the phone at its native resolution (1920×1080). It needs a virtual display. Install the MikeTheTech Virtual Display Driver once (Southbridge then picks it up as `\\.\DISPLAY41`); the display itself exists only while the mirror runs — opening the viewer attaches it, closing the viewer moves any windows that were on it back to the primary monitor and removes it again. The viewer opens fullscreen in landscape with the mouse pointer drawn into the frames; unchanged frames are skipped and JPEG quality adapts to stay under 200 KB, giving ~24 fps while the picture changes (the GDI capture ceiling). Touch and scroll inside the mirror move the cursor on that display, which is clipped to the real monitors while the mirror is idle.
- The *Shared Clipboard* module mirrors text and images in both directions (phone copy → PC, PC copy → Android clipboard). Android only exposes clipboard contents to a foreground app, so copies are picked up while Southbridge is open on screen.
- Android: Android 11+ (API 30), JDK 17 + Android SDK 35 for building.
