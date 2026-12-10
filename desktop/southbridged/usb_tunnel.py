from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("southbridge.usb")


def _bundled_adb_candidates() -> list[Path]:
    out: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            out.append(Path(meipass) / "bin" / "adb" / "adb.exe")
        out.append(exe_dir / "bin" / "adb" / "adb.exe")
    else:
        desktop_root = Path(__file__).resolve().parents[1]
        out.append(desktop_root / "bin" / "adb" / "adb.exe")
    return out


def find_adb() -> str | None:
    """Locate bundled adb.exe first, then PATH, Android SDK, scrcpy, or common locations."""
    for bundled in _bundled_adb_candidates():
        if bundled.is_file():
            return str(bundled)

    which = shutil.which("adb.exe") or shutil.which("adb")
    if which and which.lower().endswith(".exe") and Path(which).is_file():
        return which

    candidates = []
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Android" / "Sdk" / "platform-tools" / "adb.exe")
        candidates.append(Path(local_app_data) / "scrcpy" / "adb.exe")
        winget_path = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
        if winget_path.is_dir():
            candidates.extend(winget_path.glob("**/scrcpy*/adb.exe"))

    program_files = os.environ.get("PROGRAMFILES")
    if program_files:
        candidates.append(Path(program_files) / "Android" / "platform-tools" / "adb.exe")

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    return None


def list_adb_devices() -> list[str]:
    """Return serial numbers of connected devices in 'device' state."""
    adb = find_adb()
    if not adb:
        return []
    try:
        result = subprocess.run(
            [adb, "devices"],
            capture_output=True,
            text=True,
            timeout=8.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        devices = []
        for line in result.stdout.splitlines():
            line = line.strip()
            if not line or line.startswith("*") or line.startswith("List"):
                continue
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                devices.append(parts[0])
        return devices
    except Exception:
        return []


def find_usb_tether_info() -> dict[str, str] | None:
    """Detect active USB Tethering (RNDIS) interface on Windows without USB debugging."""
    if os.name != "nt":
        return None
    try:
        from .discovery.mdns import get_local_adapters

        for adapter in get_local_adapters(include_usb_tether=True):
            gateway = adapter.get("gateway", "")
            if adapter.get("is_usb_tether") and gateway and not gateway.startswith("169.254."):
                return {
                    "interface": adapter["name"],
                    "local_ip": adapter["ip"],
                    "phone_ip": gateway,
                }
        return None
    except Exception:
        pass
    try:
        proc = subprocess.run(
            ["netsh", "interface", "ipv4", "show", "addresses"],
            capture_output=True,
            text=True,
            timeout=2.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        current_iface = ""
        ip_addr = ""
        for raw_line in proc.stdout.splitlines():
            line = raw_line.strip()
            if line.startswith("Configuration for interface"):
                parts = line.split('"', 2)
                current_iface = parts[1] if len(parts) > 1 else line
                ip_addr = ""
            elif line.startswith("IP Address:"):
                ip_addr = line.split(":", 1)[1].strip()
            elif line.startswith("Default Gateway:"):
                gateway = line.split(":", 1)[1].strip()
                if (
                    gateway
                    and not gateway.startswith("169.254.")
                    and ip_addr
                    and not ip_addr.startswith("169.254.")
                ):
                    iface_lower = current_iface.lower()
                    if any(k in iface_lower for k in ("ethernet 2", "rndis", "remote ndis", "tether", "usb")):
                        return {
                            "interface": current_iface,
                            "local_ip": ip_addr,
                            "phone_ip": gateway,
                        }
    except Exception:
        pass
    return None


def reverse_ports(tcp_port: int = 8710, serial: str | None = None) -> tuple[bool, str]:
    """Execute `adb reverse` for the Southbridge control port over USB."""
    adb = find_adb()
    if not adb:
        return False, "adb.exe not found on system"
    try:
        # Map dedicated phone USB port 8715 -> PC daemon port (8710)
        cmd = [adb]
        if serial:
            cmd.extend(["-s", serial])
        cmd.extend(["reverse", "tcp:8715", f"tcp:{tcp_port}"])
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=8.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode == 0:
            return True, f"Port 8715 -> {tcp_port} reversed over USB"
        error = result.stderr.strip() or result.stdout.strip() or "adb reverse failed"
        return False, error
    except Exception as exc:
        return False, str(exc)


class UsbWatcher:
    """Monitors USB-connected Android devices and automatically configures ADB reverse."""

    def __init__(self, tcp_port: int = 8710, check_interval: float = 3.0, daemon: Any = None) -> None:
        self.tcp_port = tcp_port
        self.check_interval = check_interval
        self.daemon = daemon
        self._task: asyncio.Task | None = None
        self._reversed_devices: set[str] = set()
        self._last_tether_ip: str = ""
        self._dial_cooldown_until: dict[str, float] = {}

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        while True:
            connected = bool(self.daemon and self.daemon.control.primary() is not None)
            try:
                if connected:
                    # Avoid periodic netsh/adb subprocess spikes while already linked over LAN/USB.
                    await asyncio.sleep(15.0)
                    continue
                # 1. Check for USB Tethering (no USB debugging required)
                tether_info = await asyncio.to_thread(find_usb_tether_info)
                if tether_info:
                    phone_ip = tether_info["phone_ip"]
                    if phone_ip != self._last_tether_ip:
                        self._last_tether_ip = phone_ip
                        self._dial_cooldown_until.pop(phone_ip, None)
                        log.info(
                            "USB Mode active: USB Tethering '%s' detected (phone %s ⇄ PC %s, 0ms latency)",
                            tether_info["interface"],
                            phone_ip,
                            tether_info["local_ip"],
                        )
                    if (
                        self.daemon
                        and self.daemon.control.primary() is None
                        and time.monotonic() >= self._dial_cooldown_until.get(phone_ip, 0.0)
                    ):
                        try:
                            # Dial phone over physical USB cable
                            resp = await self.daemon.control.dial(phone_ip, self.tcp_port, timeout=2.5)
                            if isinstance(resp, str) and resp.startswith("Connected"):
                                log.info("Auto-connected to phone at %s over USB tether!", phone_ip)
                                self._dial_cooldown_until.pop(phone_ip, None)
                            elif isinstance(resp, str) and resp.startswith("Already connected"):
                                self._dial_cooldown_until.pop(phone_ip, None)
                            else:
                                self._dial_cooldown_until[phone_ip] = time.monotonic() + 20.0
                                log.debug("USB tether dial deferred (%s): %s", phone_ip, resp)
                        except Exception as dial_exc:
                            self._dial_cooldown_until[phone_ip] = time.monotonic() + 20.0
                            log.debug("Auto-dial over USB tether (%s): %s", phone_ip, dial_exc)
                else:
                    self._last_tether_ip = ""
                    self._dial_cooldown_until.clear()

                # 2. Check for ADB devices (if USB debugging happens to be on)
                devices = await asyncio.to_thread(list_adb_devices)
                current_set = set(devices)
                new_devices = current_set - self._reversed_devices
                if new_devices:
                    for serial in new_devices:
                        ok, _msg = await asyncio.to_thread(reverse_ports, self.tcp_port, serial)
                        if ok:
                            self._reversed_devices.add(serial)
                            log.info(
                                "USB Mode active: device '%s' connected via ADB, "
                                "port %d reversed (0ms latency)",
                                serial,
                                self.tcp_port,
                            )
                elif not current_set:
                    self._reversed_devices.clear()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                log.debug("USB watcher poll: %s", exc)

            await asyncio.sleep(self.check_interval)
