"""Native SetupAPI + CoreAudio lifecycle helper for the bundled UnitraMic driver.

Bundles ``unitra-ai/Unitra.Mic.Driver`` (MIT + MS-PL, Microsoft attestation-signed)
unmodified under ``southbridged/drivers/unitra_mic/``. Creating ``ROOT\\VirtualAudioDriver``
via SetupAPI avoids shipping proprietary WDK ``devcon.exe``, prevents duplicate ghost
devnodes or clobbering third-party installs, and snapshots/restores default CoreAudio
endpoints so ``Unitra Speaker`` never hijacks the user's speakers.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import logging
import os
import platform
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

log = logging.getLogger("southbridge.platform.unitra_mic")

UNITRA_HARDWARE_ID = "ROOT\\VirtualAudioDriver"
UNITRA_RENDER_ENDPOINT = "Speakers (Unitra Virtual Audio Cable)"
UNITRA_CAPTURE_ENDPOINT = "Microphone Array (Unitra Virtual Audio Cable)"
MIN_WIN10_BUILD = 19041
REG_SUBKEY = r"SOFTWARE\Southbridge"
REG_OWNED_VALUE = "UnitraOwned"
REG_OEM_INF_VALUE = "UnitraOemInf"

# GUID_DEVCLASS_MEDIA = {4d36e96c-e325-11ce-bfc1-08002be10318}
_MEDIA_CLASS_GUID_BYTES = (
    b"\x6c\xe9\x36\x4d\x25\xe3\xce\x11\xbf\xc1\x08\x00\x2b\xe1\x03\x18"
)
_DIGCF_NONE = 0x00000000
_DICD_GENERATE_ID = 0x00000001
_DIF_REMOVE = 0x00000005
_DIF_REGISTERDEVICE = 0x00000019
_SPDRP_HARDWAREID = 0x00000001
_SPDRP_DEVICEDESC = 0x00000000
_SPDRP_DRIVER = 0x00000009
_SPOST_PATH = 1
_INSTALLFLAG_FORCE = 0x00000001
_SUOI_FORCEDELETE = 0x00000001
_DN_STARTED = 0x00000008
_CR_SUCCESS = 0


def _result_file_path() -> Path:
    from ..config import config_dir

    return config_dir() / "unitra_install_result.json"


def unitra_driver_dir() -> Path:
    """Locate the bundled, unmodified Microsoft-signed UnitraMic package."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            frozen_dir = Path(meipass) / "southbridged" / "drivers" / "unitra_mic"
            if frozen_dir.is_dir():
                return frozen_dir
    return Path(__file__).resolve().parents[1] / "drivers" / "unitra_mic"


def is_os_supported() -> tuple[bool, str]:
    """Gate UnitraMic x64 attestation driver on Windows 10 2004+ / Windows 11 x64."""
    if sys.platform != "win32":
        return False, "Built-in Unitra Virtual Mic driver is Windows-only."
    machine = (platform.machine() or "").lower()
    arch_w64 = (os.environ.get("PROCESSOR_ARCHITEW6432", "") or "").lower()
    if machine not in ("amd64", "x86_64") and arch_w64 != "amd64":
        return False, f"Built-in Unitra Virtual Mic requires 64-bit Windows (found {machine or 'unknown'})."
    try:
        build = int(sys.getwindowsversion().build)
    except Exception:
        build = 0
    if build < MIN_WIN10_BUILD:
        return (
            False,
            f"Built-in Unitra Virtual Mic requires Windows 10 build {MIN_WIN10_BUILD}+ (found {build}).",
        )
    return True, "ok"


def is_admin() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _read_ownership_registry() -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, ""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, REG_SUBKEY, 0, winreg.KEY_READ) as key:
            owned_val, _ = winreg.QueryValueEx(key, REG_OWNED_VALUE)
            try:
                oem_inf, _ = winreg.QueryValueEx(key, REG_OEM_INF_VALUE)
            except FileNotFoundError:
                oem_inf = ""
            return bool(int(owned_val)), str(oem_inf or "")
    except OSError:
        return False, ""


def _write_ownership_registry(owned: bool, oem_inf: str = "") -> None:
    if sys.platform != "win32":
        return
    try:
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, REG_SUBKEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, REG_OWNED_VALUE, 0, winreg.REG_DWORD, 1 if owned else 0)
            if oem_inf:
                winreg.SetValueEx(key, REG_OEM_INF_VALUE, 0, winreg.REG_SZ, oem_inf)
            elif not owned:
                with contextlib.suppress(FileNotFoundError):
                    winreg.DeleteValue(key, REG_OEM_INF_VALUE)
    except OSError as exc:
        log.warning("could not persist Unitra ownership state: %s", exc)


def _clear_ownership_registry() -> None:
    if sys.platform != "win32":
        return
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, REG_SUBKEY, 0, winreg.KEY_SET_VALUE) as key:
            for val in (REG_OWNED_VALUE, REG_OEM_INF_VALUE):
                with contextlib.suppress(FileNotFoundError):
                    winreg.DeleteValue(key, val)
    except OSError:
        pass


class _SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("ClassGuid", ctypes.c_ubyte * 16),
        ("DevInst", wintypes.DWORD),
        ("Reserved", ctypes.c_size_t),
    ]


def _setupapi_handles():
    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    cfgmgr32 = ctypes.WinDLL("cfgmgr32", use_last_error=True)
    newdev = ctypes.WinDLL("newdev", use_last_error=True)

    setupapi.SetupDiGetClassDevsW.argtypes = [
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        wintypes.HWND,
        wintypes.DWORD,
    ]
    setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p

    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

    setupapi.SetupDiEnumDeviceInfo.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_SP_DEVINFO_DATA),
    ]
    setupapi.SetupDiEnumDeviceInfo.restype = wintypes.BOOL

    setupapi.SetupDiGetDeviceRegistryPropertyW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_SP_DEVINFO_DATA),
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    setupapi.SetupDiGetDeviceRegistryPropertyW.restype = wintypes.BOOL

    setupapi.SetupDiCreateDeviceInfoList.argtypes = [ctypes.c_void_p, wintypes.HWND]
    setupapi.SetupDiCreateDeviceInfoList.restype = ctypes.c_void_p

    setupapi.SetupDiCreateDeviceInfoW.argtypes = [
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        wintypes.HWND,
        wintypes.DWORD,
        ctypes.POINTER(_SP_DEVINFO_DATA),
    ]
    setupapi.SetupDiCreateDeviceInfoW.restype = wintypes.BOOL

    setupapi.SetupDiSetDeviceRegistryPropertyW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_SP_DEVINFO_DATA),
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    setupapi.SetupDiSetDeviceRegistryPropertyW.restype = wintypes.BOOL

    setupapi.SetupDiCallClassInstaller.argtypes = [
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(_SP_DEVINFO_DATA),
    ]
    setupapi.SetupDiCallClassInstaller.restype = wintypes.BOOL

    setupapi.SetupCopyOEMInfW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.LPWSTR),
    ]
    setupapi.SetupCopyOEMInfW.restype = wintypes.BOOL

    setupapi.SetupUninstallOEMInfW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    setupapi.SetupUninstallOEMInfW.restype = wintypes.BOOL

    cfgmgr32.CM_Get_DevNode_Status.argtypes = [
        ctypes.POINTER(wintypes.ULONG),
        ctypes.POINTER(wintypes.ULONG),
        wintypes.DWORD,
        wintypes.ULONG,
    ]
    cfgmgr32.CM_Get_DevNode_Status.restype = wintypes.DWORD

    newdev.UpdateDriverForPlugAndPlayDevicesW.argtypes = [
        wintypes.HWND,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.BOOL),
    ]
    newdev.UpdateDriverForPlugAndPlayDevicesW.restype = wintypes.BOOL

    return setupapi, cfgmgr32, newdev


def _media_guid_buffer():
    return (ctypes.c_ubyte * 16).from_buffer_copy(_MEDIA_CLASS_GUID_BYTES)


def _read_reg_prop_str(setupapi, hdevinfo: int, devinfo: _SP_DEVINFO_DATA, prop: int) -> list[str]:
    buf = ctypes.create_string_buffer(2048)
    reg_type = wintypes.DWORD(0)
    req_size = wintypes.DWORD(0)
    ok = setupapi.SetupDiGetDeviceRegistryPropertyW(
        hdevinfo,
        ctypes.byref(devinfo),
        prop,
        ctypes.byref(reg_type),
        buf,
        len(buf),
        ctypes.byref(req_size),
    )
    if not ok:
        return []
    count = min(req_size.value, len(buf))
    raw = buf.raw[:count].decode("utf-16-le", errors="ignore")
    return [part for part in raw.split("\x00") if part]


def _enumerate_unitra_devnodes() -> list[dict[str, Any]]:
    if sys.platform != "win32":
        return []
    setupapi, cfgmgr32, _ = _setupapi_handles()
    guid = _media_guid_buffer()
    hdevinfo = setupapi.SetupDiGetClassDevsW(ctypes.byref(guid), None, None, _DIGCF_NONE)
    invalid = ctypes.c_void_p(-1).value
    if not hdevinfo or hdevinfo == invalid:
        return []
    found: list[dict[str, Any]] = []
    try:
        idx = 0
        while True:
            devinfo = _SP_DEVINFO_DATA()
            devinfo.cbSize = ctypes.sizeof(_SP_DEVINFO_DATA)
            if not setupapi.SetupDiEnumDeviceInfo(hdevinfo, idx, ctypes.byref(devinfo)):
                break
            idx += 1
            hwids = [h.lower() for h in _read_reg_prop_str(setupapi, hdevinfo, devinfo, _SPDRP_HARDWAREID)]
            if UNITRA_HARDWARE_ID.lower() not in hwids:
                continue
            status = wintypes.ULONG(0)
            problem = wintypes.ULONG(0)
            cm_rc = cfgmgr32.CM_Get_DevNode_Status(
                ctypes.byref(status), ctypes.byref(problem), devinfo.DevInst, 0
            )
            driver_vals = _read_reg_prop_str(setupapi, hdevinfo, devinfo, _SPDRP_DRIVER)
            desc_vals = _read_reg_prop_str(setupapi, hdevinfo, devinfo, _SPDRP_DEVICEDESC)
            found.append(
                {
                    "devinst": int(devinfo.DevInst),
                    "status": int(status.value),
                    "problem": int(problem.value),
                    "started": bool(cm_rc == _CR_SUCCESS and (status.value & _DN_STARTED)),
                    "has_driver": bool(driver_vals),
                    "desc": desc_vals[0] if desc_vals else "",
                }
            )
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdevinfo)
    return found


def _coreaudio_device_map() -> dict[str, str]:
    """Return {endpoint_id: friendly_name} for active Windows CoreAudio endpoints."""
    mapping: dict[str, str] = {}
    if sys.platform != "win32":
        return mapping
    try:
        import comtypes
        from pycaw.pycaw import AudioUtilities

        with contextlib.suppress(Exception):
            comtypes.CoInitialize()
        for dev in AudioUtilities.GetAllDevices():
            dev_id = getattr(dev, "id", None)
            name = getattr(dev, "FriendlyName", None)
            if dev_id and name:
                mapping[str(dev_id)] = str(name)
    except Exception as exc:
        log.debug("CoreAudio endpoint map unavailable: %s", exc)
    return mapping


def _get_policy_config():
    import comtypes
    from comtypes import CLSCTX_ALL, COMMETHOD, GUID, HRESULT, IUnknown

    class IPolicyConfig(IUnknown):
        _iid_ = GUID("{f8679f50-850a-41cf-9c72-430f290290c8}")
        _methods_ = [
            COMMETHOD(
                [],
                HRESULT,
                "GetMixFormat",
                (["in"], ctypes.c_wchar_p, "dev"),
                (["out"], ctypes.POINTER(ctypes.c_void_p), "fmt"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "GetDeviceFormat",
                (["in"], ctypes.c_wchar_p, "dev"),
                (["in"], ctypes.c_int, "default_fmt"),
                (["out"], ctypes.POINTER(ctypes.c_void_p), "fmt"),
            ),
            COMMETHOD([], HRESULT, "ResetDeviceFormat", (["in"], ctypes.c_wchar_p, "dev")),
            COMMETHOD(
                [],
                HRESULT,
                "SetDeviceFormat",
                (["in"], ctypes.c_wchar_p, "dev"),
                (["in"], ctypes.c_void_p, "ep"),
                (["in"], ctypes.c_void_p, "mix"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "GetProcessingPeriod",
                (["in"], ctypes.c_wchar_p, "dev"),
                (["in"], ctypes.c_int, "default_fmt"),
                (["out"], ctypes.POINTER(ctypes.c_longlong), "p1"),
                (["out"], ctypes.POINTER(ctypes.c_longlong), "p2"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "SetProcessingPeriod",
                (["in"], ctypes.c_wchar_p, "dev"),
                (["in"], ctypes.POINTER(ctypes.c_longlong), "p"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "GetShareMode",
                (["in"], ctypes.c_wchar_p, "dev"),
                (["out"], ctypes.c_void_p, "m"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "SetShareMode",
                (["in"], ctypes.c_wchar_p, "dev"),
                (["in"], ctypes.c_void_p, "m"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "GetPropertyValue",
                (["in"], ctypes.c_wchar_p, "dev"),
                (["in"], ctypes.c_void_p, "key"),
                (["out"], ctypes.c_void_p, "val"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "SetPropertyValue",
                (["in"], ctypes.c_wchar_p, "dev"),
                (["in"], ctypes.c_void_p, "key"),
                (["in"], ctypes.c_void_p, "val"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "SetDefaultEndpoint",
                (["in"], ctypes.c_wchar_p, "wszDeviceId"),
                (["in"], ctypes.c_int, "eRole"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "SetEndpointVisibility",
                (["in"], ctypes.c_wchar_p, "wszDeviceId"),
                (["in"], ctypes.c_int, "bVisible"),
            ),
        ]

    clsid = GUID("{870af99c-171d-4f9e-af0d-e63df40c2bc9}")
    return comtypes.CoCreateInstance(clsid, IPolicyConfig, CLSCTX_ALL)


def _snapshot_default_endpoints() -> dict[tuple[int, int], str]:
    """Capture default endpoint IDs for (eRender/eCapture, eConsole/eMultimedia/eCommunications)."""
    snapshot: dict[tuple[int, int], str] = {}
    if sys.platform != "win32":
        return snapshot
    try:
        import comtypes
        from comtypes import CLSCTX_ALL
        from pycaw.constants import CLSID_MMDeviceEnumerator
        from pycaw.pycaw import IMMDeviceEnumerator

        with contextlib.suppress(Exception):
            comtypes.CoInitialize()
        enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, CLSCTX_ALL)
        for flow in (0, 1):  # eRender=0, eCapture=1
            for role in (0, 1, 2):  # eConsole=0, eMultimedia=1, eCommunications=2
                try:
                    ep = enum.GetDefaultAudioEndpoint(flow, role)
                    dev_id = ep.GetId() if ep else None
                    if dev_id:
                        snapshot[(flow, role)] = str(dev_id)
                except Exception:
                    continue
    except Exception as exc:
        log.warning("could not snapshot default audio endpoints: %s", exc)
    return snapshot


def _is_unitra_endpoint_id(dev_id: str, id_to_name: dict[str, str]) -> bool:
    name = id_to_name.get(dev_id, "").lower()
    return "unitra" in name


def _restore_hijacked_defaults(snapshot: dict[tuple[int, int], str]) -> int:
    """Restore any Windows default audio role that switched onto Unitra after PnP install."""
    if sys.platform != "win32" or not snapshot:
        return 0
    restored = 0
    try:
        import comtypes
        from comtypes import CLSCTX_ALL
        from pycaw.constants import CLSID_MMDeviceEnumerator
        from pycaw.pycaw import IMMDeviceEnumerator

        with contextlib.suppress(Exception):
            comtypes.CoInitialize()
        current_names = _coreaudio_device_map()
        enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, CLSCTX_ALL)
        policy = None
        for (flow, role), saved_id in snapshot.items():
            if not saved_id or _is_unitra_endpoint_id(saved_id, current_names):
                continue
            try:
                cur_ep = enum.GetDefaultAudioEndpoint(flow, role)
                cur_id = str(cur_ep.GetId()) if cur_ep else ""
            except Exception:
                continue
            if cur_id != saved_id and _is_unitra_endpoint_id(cur_id, current_names):
                if policy is None:
                    policy = _get_policy_config()
                policy.SetDefaultEndpoint(saved_id, role)
                restored += 1
    except Exception as exc:
        log.warning("failed restoring default audio endpoint: %s", exc)
    return restored


def _wait_for_unitra_endpoints(timeout_s: float = 4.0) -> bool:
    deadline = time.monotonic() + max(0.2, timeout_s)
    while time.monotonic() < deadline:
        names = [n.lower() for n in _coreaudio_device_map().values()]
        if any("unitra" in n for n in names):
            time.sleep(0.5)
            return True
        time.sleep(0.25)
    return False


def inspect_unitra_status() -> dict[str, Any]:
    """Return non-privileged inspection of UnitraMic driver files, devnode, and endpoints."""
    supported, reason = is_os_supported()
    drv_dir = unitra_driver_dir()
    inf_path = drv_dir / "VirtualAudioDriver.inf"
    sys_path = drv_dir / "VirtualAudioDriver.sys"
    cat_path = drv_dir / "virtualaudiodriver.cat"
    bundle_ready = inf_path.is_file() and sys_path.is_file() and cat_path.is_file()
    nodes = _enumerate_unitra_devnodes() if sys.platform == "win32" else []
    devnode_exists = bool(nodes)
    devnode_healthy = any(n["started"] and n["problem"] == 0 and n["has_driver"] for n in nodes)
    ep_names = list(_coreaudio_device_map().values())
    render_ready = any(
        "unitra virtual audio cable" in n.lower() and "microphone" not in n.lower()
        for n in ep_names
    )
    capture_ready = any(
        "unitra virtual audio cable" in n.lower() and "microphone" in n.lower()
        for n in ep_names
    )
    owned, oem_inf = _read_ownership_registry()
    return {
        "supported": supported,
        "reason": reason,
        "bundle_ready": bundle_ready,
        "driver_dir": str(drv_dir),
        "devnode_exists": devnode_exists,
        "devnode_healthy": devnode_healthy,
        "render_ready": render_ready,
        "capture_ready": capture_ready,
        "owned": owned,
        "oem_inf": oem_inf,
    }


def _persist_cli_result(result: dict[str, Any]) -> None:
    try:
        path = _result_file_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(result), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        log.debug("could not write unitra install result: %s", exc)


def read_last_install_result() -> dict[str, Any] | None:
    path = _result_file_path()
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def install_unitra_mic() -> dict[str, Any]:
    """Install the Microsoft-signed UnitraMic driver idempotently via SetupAPI."""
    supported, reason = is_os_supported()
    if not supported:
        res = {
            "ok": False,
            "installed": False,
            "already_present": False,
            "reboot_required": False,
            "restored_defaults": 0,
            "message": reason,
        }
        _persist_cli_result(res)
        return res

    drv_dir = unitra_driver_dir()
    inf_path = drv_dir / "VirtualAudioDriver.inf"
    sys_path = drv_dir / "VirtualAudioDriver.sys"
    cat_path = drv_dir / "virtualaudiodriver.cat"
    if not (inf_path.is_file() and sys_path.is_file() and cat_path.is_file()):
        res = {
            "ok": False,
            "installed": False,
            "already_present": False,
            "reboot_required": False,
            "restored_defaults": 0,
            "message": f"Bundled UnitraMic driver files missing in {drv_dir}.",
        }
        _persist_cli_result(res)
        return res

    if not is_admin():
        res = {
            "ok": False,
            "installed": False,
            "already_present": False,
            "reboot_required": False,
            "restored_defaults": 0,
            "message": "Administrator permission is required to install the virtual audio driver.",
        }
        _persist_cli_result(res)
        return res

    nodes = _enumerate_unitra_devnodes()
    devnode_exists = bool(nodes)
    devnode_healthy = any(n["started"] and n["problem"] == 0 and n["has_driver"] for n in nodes)
    if devnode_exists and devnode_healthy:
        owned, oem_inf = _read_ownership_registry()
        if not owned:
            _write_ownership_registry(False, oem_inf)
        res = {
            "ok": True,
            "installed": True,
            "already_present": True,
            "reboot_required": False,
            "restored_defaults": 0,
            "message": "Virtual audio driver (Unitra Virtual Audio Cable) is already installed.",
        }
        _persist_cli_result(res)
        return res

    snapshot = _snapshot_default_endpoints()
    setupapi, _, newdev = _setupapi_handles()

    dest_buf = ctypes.create_unicode_buffer(260)
    dest_file = wintypes.LPWSTR()
    if not setupapi.SetupCopyOEMInfW(
        str(inf_path),
        None,
        _SPOST_PATH,
        0,
        dest_buf,
        260,
        None,
        ctypes.byref(dest_file),
    ):
        err = ctypes.get_last_error()
        res = {
            "ok": False,
            "installed": False,
            "already_present": False,
            "reboot_required": False,
            "restored_defaults": 0,
            "message": f"SetupCopyOEMInfW failed (Win32 error {err}).",
        }
        _persist_cli_result(res)
        return res

    oem_inf_name = Path(dest_buf.value).name if dest_buf.value else ""
    if not devnode_exists:
        guid = _media_guid_buffer()
        hdevinfo = setupapi.SetupDiCreateDeviceInfoList(ctypes.byref(guid), None)
        invalid = ctypes.c_void_p(-1).value
        if not hdevinfo or hdevinfo == invalid:
            err = ctypes.get_last_error()
            res = {
                "ok": False,
                "installed": False,
                "already_present": False,
                "reboot_required": False,
                "restored_defaults": 0,
                "message": f"SetupDiCreateDeviceInfoList failed (Win32 error {err}).",
            }
            _persist_cli_result(res)
            return res
        try:
            devinfo = _SP_DEVINFO_DATA()
            devinfo.cbSize = ctypes.sizeof(_SP_DEVINFO_DATA)
            if not setupapi.SetupDiCreateDeviceInfoW(
                hdevinfo,
                "MEDIA",
                ctypes.byref(guid),
                None,
                None,
                _DICD_GENERATE_ID,
                ctypes.byref(devinfo),
            ):
                err = ctypes.get_last_error()
                res = {
                    "ok": False,
                    "installed": False,
                    "already_present": False,
                    "reboot_required": False,
                    "restored_defaults": 0,
                    "message": f"SetupDiCreateDeviceInfoW failed (Win32 error {err}).",
                }
                _persist_cli_result(res)
                return res

            hwid_multi_sz = (UNITRA_HARDWARE_ID + "\x00\x00").encode("utf-16-le")
            buf = ctypes.create_string_buffer(hwid_multi_sz, len(hwid_multi_sz))
            if not setupapi.SetupDiSetDeviceRegistryPropertyW(
                hdevinfo,
                ctypes.byref(devinfo),
                _SPDRP_HARDWAREID,
                buf,
                len(hwid_multi_sz),
            ):
                err = ctypes.get_last_error()
                res = {
                    "ok": False,
                    "installed": False,
                    "already_present": False,
                    "reboot_required": False,
                    "restored_defaults": 0,
                    "message": f"SetupDiSetDeviceRegistryPropertyW failed (Win32 error {err}).",
                }
                _persist_cli_result(res)
                return res

            if not setupapi.SetupDiCallClassInstaller(_DIF_REGISTERDEVICE, hdevinfo, ctypes.byref(devinfo)):
                err = ctypes.get_last_error()
                res = {
                    "ok": False,
                    "installed": False,
                    "already_present": False,
                    "reboot_required": False,
                    "restored_defaults": 0,
                    "message": f"DIF_REGISTERDEVICE failed (Win32 error {err}).",
                }
                _persist_cli_result(res)
                return res
        finally:
            setupapi.SetupDiDestroyDeviceInfoList(hdevinfo)

    reboot_required = wintypes.BOOL(0)
    if not newdev.UpdateDriverForPlugAndPlayDevicesW(
        None,
        UNITRA_HARDWARE_ID,
        str(inf_path),
        _INSTALLFLAG_FORCE,
        ctypes.byref(reboot_required),
    ):
        err = ctypes.get_last_error()
        res = {
            "ok": False,
            "installed": False,
            "already_present": devnode_exists,
            "reboot_required": bool(reboot_required.value),
            "restored_defaults": 0,
            "message": f"UpdateDriverForPlugAndPlayDevicesW failed (Win32 error {err}).",
        }
        _persist_cli_result(res)
        return res

    _write_ownership_registry(True, oem_inf_name)
    _wait_for_unitra_endpoints(timeout_s=4.0)
    restored = _restore_hijacked_defaults(snapshot)
    need_reboot = bool(reboot_required.value)
    msg = (
        "Installed Unitra Virtual Audio Cable. Restart Windows to activate it."
        if need_reboot
        else (
            "Installed Unitra Virtual Audio Cable. "
            f"Select '{UNITRA_CAPTURE_ENDPOINT}' in your voice/meeting apps."
        )
    )
    res = {
        "ok": True,
        "installed": True,
        "already_present": False,
        "reboot_required": need_reboot,
        "restored_defaults": restored,
        "oem_inf": oem_inf_name,
        "message": msg,
    }
    _persist_cli_result(res)
    return res


def uninstall_unitra_mic() -> dict[str, Any]:
    """Remove Southbridge-owned ROOT\\VirtualAudioDriver devnodes and OEM INF."""
    if sys.platform != "win32":
        return {"ok": True, "removed": False, "message": "Not running on Windows."}
    if not is_admin():
        return {
            "ok": False,
            "removed": False,
            "message": "Administrator permission is required to uninstall the driver.",
        }

    owned, oem_inf = _read_ownership_registry()
    if not owned:
        return {
            "ok": True,
            "removed": False,
            "message": "Virtual audio driver was not installed by Southbridge; leaving intact.",
        }

    setupapi, _, _ = _setupapi_handles()
    guid = _media_guid_buffer()
    hdevinfo = setupapi.SetupDiGetClassDevsW(ctypes.byref(guid), None, None, _DIGCF_NONE)
    invalid = ctypes.c_void_p(-1).value
    removed_nodes = 0
    if hdevinfo and hdevinfo != invalid:
        try:
            idx = 0
            while True:
                devinfo = _SP_DEVINFO_DATA()
                devinfo.cbSize = ctypes.sizeof(_SP_DEVINFO_DATA)
                if not setupapi.SetupDiEnumDeviceInfo(hdevinfo, idx, ctypes.byref(devinfo)):
                    break
                idx += 1
                hwids = [
                    h.lower() for h in _read_reg_prop_str(setupapi, hdevinfo, devinfo, _SPDRP_HARDWAREID)
                ]
                if UNITRA_HARDWARE_ID.lower() in hwids and setupapi.SetupDiCallClassInstaller(
                    _DIF_REMOVE, hdevinfo, ctypes.byref(devinfo)
                ):
                    removed_nodes += 1
        finally:
            setupapi.SetupDiDestroyDeviceInfoList(hdevinfo)

    if oem_inf:
        setupapi.SetupUninstallOEMInfW(oem_inf, _SUOI_FORCEDELETE, None)

    _clear_ownership_registry()
    return {
        "ok": True,
        "removed": removed_nodes > 0,
        "message": f"Removed {removed_nodes} Southbridge virtual audio devnode(s).",
    }


def launch_elevated_install(timeout_s: float = 120.0) -> dict[str, Any]:
    """Trigger UAC elevation to run ``southbridged --install-unitra-mic`` and return its result."""
    if sys.platform != "win32":
        return {"ok": False, "message": "Windows-only feature."}
    if is_admin():
        return install_unitra_mic()

    supported, reason = is_os_supported()
    if not supported:
        return {"ok": False, "message": reason}

    result_path = _result_file_path()
    with contextlib.suppress(OSError):
        if result_path.exists():
            result_path.unlink()

    if getattr(sys, "frozen", False):
        exe = sys.executable
        params = "--install-unitra-mic"
        work_dir = str(Path(sys.executable).resolve().parent)
    else:
        exe = sys.executable
        params = "-m southbridged --install-unitra-mic"
        work_dir = str(Path(__file__).resolve().parents[2])

    class _SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hMonitor", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    see_mask_nocloseprocess = 0x00000040

    info = _SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    info.fMask = see_mask_nocloseprocess
    info.lpVerb = "runas"
    info.lpFile = exe
    info.lpParameters = params
    info.lpDirectory = work_dir
    info.nShow = 0  # SW_HIDE

    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        err = ctypes.get_last_error()
        if err == 1223:  # ERROR_CANCELLED
            return {"ok": False, "message": "Administrator permission was cancelled."}
        return {"ok": False, "message": f"Could not elevate installer (Win32 error {err})."}

    exit_code = wintypes.DWORD(1)
    if info.hProcess:
        try:
            kernel32.WaitForSingleObject(info.hProcess, int(max(1.0, timeout_s) * 1000))
            kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(exit_code))
        finally:
            kernel32.CloseHandle(info.hProcess)

    recorded = read_last_install_result()
    if recorded is not None:
        return recorded
    if exit_code.value == 0:
        status = inspect_unitra_status()
        if status.get("devnode_healthy"):
            return {"ok": True, "installed": True, "message": "Installed Unitra Virtual Audio Cable."}
    return {"ok": False, "message": f"Driver installer exited with code {exit_code.value}."}
