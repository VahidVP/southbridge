from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from ..config import config_dir
from ..protocol import Channel, Frame, MsgType
from .base import Plugin

log = logging.getLogger("southbridge.plugin.telemetry_hud")

_ADL_CONTEXT = None
_ADL_LIBRARY = None
_ADL_ALLOCATOR = None
_CPU_TEMP_CACHE: tuple[float, float | None] = (0.0, None)
_CPU_SENSOR_WARNING_SHOWN = False
_SENSOR_TASK = "SouthbridgeSensorAgent"
_sensor_agent_kick_at = 0.0


def _sensor_agent_file() -> Path:
    return config_dir() / "sensor.json"


def _is_elevated() -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _sensor_helper() -> Path | None:
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            candidates.append(Path(meipass) / "bin" / "Southbridge.SensorHost.exe")
            candidates.append(Path(meipass) / "sensor_host" / "Southbridge.SensorHost.dll")
        candidates.append(exe_dir / "bin" / "Southbridge.SensorHost.exe")
    else:
        desktop_root = Path(__file__).resolve().parents[2]
        candidates.append(desktop_root / "bin" / "Southbridge.SensorHost.exe")
        candidates.append(desktop_root / "sensor_host" / "publish" / "Southbridge.SensorHost.dll")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _dotnet_exe() -> str | None:
    dotnet = shutil.which("dotnet")
    if dotnet is None:
        base = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        dotnet = str(Path(base) / "dotnet" / "dotnet.exe")
    return dotnet if Path(dotnet).is_file() else None


def _run_sensor_helper() -> tuple[float | None, str | None]:
    """Run the bundled CPU sensor host directly; only works when elevated."""
    helper = _sensor_helper()
    if helper is None:
        _warn_cpu_sensor_once("bundled CPU sensor host is missing")
        return None, None
    if helper.suffix.lower() == ".exe":
        cmd = [str(helper)]
    else:
        dotnet = _dotnet_exe()
        if dotnet is None:
            _warn_cpu_sensor_once("the .NET 8 runtime is unavailable")
            return None, None
        cmd = [dotnet, str(helper)]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=3.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
        payload = json.loads(result.stdout) if result.returncode == 0 else {}
        error = payload.get("error")
        value = payload.get("cpuTemperature")
        temperature = float(value) if value is not None else None
        if temperature is not None and not 0.0 < temperature < 130.0:
            temperature = None
        return temperature, str(error) if error else None
    except (OSError, subprocess.SubprocessError, ValueError, json.JSONDecodeError) as exc:
        _warn_cpu_sensor_once(f"CPU sensor read failed: {exc}")
        return None, None


def _read_sensor_agent() -> tuple[float | None, str | None, float | None]:
    """Read the elevated sensor agent's published reading.

    Returns (temperature, error, age_seconds); age is None when unreadable.
    """
    path = _sensor_agent_file()
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        age = max(0.0, time.time() - path.stat().st_mtime)
    except (OSError, ValueError):
        return None, None, None
    if not isinstance(payload, dict):
        return None, None, age
    value = payload.get("cpuTemperature")
    temperature = None
    if value is not None:
        try:
            temperature = float(value)
        except (TypeError, ValueError):
            temperature = None
        if temperature is not None and not 0.0 < temperature < 130.0:
            temperature = None
    error = payload.get("error")
    return temperature, str(error) if error else None, age


def _kick_sensor_agent() -> bool:
    """Ask Task Scheduler to (re)start the elevated sensor agent, at most once a minute."""
    global _sensor_agent_kick_at
    now = time.monotonic()
    if now - _sensor_agent_kick_at < 60.0:
        return False
    _sensor_agent_kick_at = now
    try:
        result = subprocess.run(
            ["schtasks", "/Run", "/TN", _SENSOR_TASK],
            capture_output=True,
            text=True,
            timeout=10.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if result.returncode != 0:
        log.debug("sensor agent kick failed: %s", (result.stderr or result.stdout or "").strip())
        return False
    return True


def _win_cpu_temp() -> float | None:
    """Read CPU DTS sensors: through the elevated agent, or directly when elevated."""
    global _CPU_TEMP_CACHE
    now = time.monotonic()
    cached_at, cached_value = _CPU_TEMP_CACHE
    if now - cached_at < 5.0:
        return cached_value

    if os.name != "nt":
        return None

    temperature: float | None = None
    error: str | None = None

    if _is_elevated():
        temperature, error = _run_sensor_helper()
    else:
        temperature, error, age = _read_sensor_agent()
        if age is None or age > 8.0:
            if _kick_sensor_agent():
                for _ in range(12):
                    time.sleep(0.25)
                    temperature, error, age = _read_sensor_agent()
                    if age is not None and age <= 8.0:
                        break
            if age is None or age > 8.0:
                _CPU_TEMP_CACHE = (now, None)
                _warn_cpu_sensor_once(
                    "the elevated sensor agent is not publishing readings; run "
                    "scripts\\install_sensor_task.ps1 once as Administrator"
                )
                return None

    _CPU_TEMP_CACHE = (now, temperature)
    if temperature is None:
        _warn_cpu_sensor_once(
            str(error or "no CPU DTS value returned; check that the PawnIO sensor driver is available")
        )
    return temperature


def _warn_cpu_sensor_once(message: str) -> None:
    global _CPU_SENSOR_WARNING_SHOWN
    if not _CPU_SENSOR_WARNING_SHOWN:
        log.warning("CPU temperature unavailable: %s", message)
        _CPU_SENSOR_WARNING_SHOWN = True


def _cpu_temperature() -> float | None:
    try:
        import psutil

        if hasattr(psutil, "sensors_temperatures"):
            sensors = psutil.sensors_temperatures() or {}
            for key in ("coretemp", "k10temp", "zenpower", "cpu_thermal"):
                entries = sensors.get(key) or []
                values = [float(entry.current) for entry in entries if entry.current and entry.current > 0]
                if values:
                    return max(values)
    except Exception:
        pass
    if os.name == "nt":
        return _win_cpu_temp()
    return None


def _cpu_stats() -> dict:
    try:
        import psutil

        return {
            "cpu_u": psutil.cpu_percent(interval=None),
            "cpu_t": _cpu_temperature(),
            "mem_u": psutil.virtual_memory().percent,
        }
    except Exception:
        return {"cpu_u": 0.0, "cpu_t": None, "mem_u": 0.0}


class _ADLSingleSensorData(ctypes.Structure):
    _fields_ = [("supported", ctypes.c_int), ("value", ctypes.c_int)]


class _ADLPMLogDataOutput(ctypes.Structure):
    _fields_ = [("size", ctypes.c_int), ("sensors", _ADLSingleSensorData * 256)]


def _amd_gpu_stats() -> dict | None:
    """Read Radeon edge temperature and graphics activity through AMD ADL."""
    global _ADL_CONTEXT, _ADL_LIBRARY, _ADL_ALLOCATOR
    if os.name != "nt":
        return None
    try:
        if _ADL_CONTEXT is None:
            library = ctypes.CDLL("atiadlxx.dll")
            allocator_library = ctypes.CDLL("msvcrt.dll")
            allocator_library.malloc.argtypes = [ctypes.c_size_t]
            allocator_library.malloc.restype = ctypes.c_void_p
            allocator_type = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_int)
            allocator = allocator_type(
                lambda size: allocator_library.malloc(max(0, int(size)))
            )

            create = library.ADL2_Main_Control_Create
            create.argtypes = [allocator_type, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
            create.restype = ctypes.c_int
            context = ctypes.c_void_p()
            if create(allocator, 1, ctypes.byref(context)) != 0:
                return None

            library.ADL2_New_QueryPMLogData_Get.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.POINTER(_ADLPMLogDataOutput),
            ]
            library.ADL2_New_QueryPMLogData_Get.restype = ctypes.c_int
            _ADL_LIBRARY = library
            _ADL_ALLOCATOR = allocator
            _ADL_CONTEXT = context

        data = _ADLPMLogDataOutput()
        data.size = ctypes.sizeof(data)
        query = _ADL_LIBRARY.ADL2_New_QueryPMLogData_Get
        if query(_ADL_CONTEXT, 0, ctypes.byref(data)) != 0:
            return None

        # ADL_PMLOG_INFO_ACTIVITY_GFX is 19; 40 is PCIe bus speed.
        activity = data.sensors[19]
        edge_temp = data.sensors[8]
        hotspot_temp = data.sensors[27]
        temperature = edge_temp if edge_temp.supported else hotspot_temp
        return {
            "gpu_u": float(activity.value) if activity.supported else 0.0,
            "gpu_t": float(temperature.value) if temperature.supported else None,
        }
    except Exception as exc:
        log.debug("AMD ADL telemetry unavailable: %s", exc)
        return None


def _nvidia_gpu_stats() -> dict | None:
    try:
        import pynvml

        pynvml.nvmlInit()
        try:
            device = pynvml.nvmlDeviceGetHandleByIndex(0)
            utilization = pynvml.nvmlDeviceGetUtilizationRates(device)
            temperature = pynvml.nvmlDeviceGetTemperature(device, pynvml.NVML_TEMPERATURE_GPU)
            return {"gpu_u": float(utilization.gpu), "gpu_t": float(temperature)}
        finally:
            pynvml.nvmlShutdown()
    except Exception:
        return None


def _gpu_stats() -> dict:
    amd = _amd_gpu_stats()
    if amd is not None:
        return amd
    nvidia = _nvidia_gpu_stats()
    if nvidia is not None:
        return nvidia
    return {"gpu_u": 0.0, "gpu_t": None}


def _read_stats() -> dict:
    return {**_cpu_stats(), **_gpu_stats(), "ts": int(time.time() * 1000)}


class TelemetryHudPlugin(Plugin):
    name = "telemetry_hud"
    channels = (int(Channel.TELEMETRY),)
    msg_types = (int(MsgType.TELEMETRY),)
    interval_s = 1.0

    def __init__(self, enabled: bool = True) -> None:
        super().__init__(enabled)
        self._next = 0.0
        self._send = None
        self.last_payload: dict = {}
        self._sample_task: asyncio.Task | None = None

    def bind_sender(self, send_fn) -> None:
        self._send = send_fn

    def tick(self, now: float) -> None:
        if self._send is None or now < self._next:
            return
        if self._sample_task is not None and not self._sample_task.done():
            return
        self._next = now + self.interval_s
        self._sample_task = asyncio.create_task(self._sample_and_send())

    async def _sample_and_send(self) -> None:
        try:
            stats = await asyncio.to_thread(_read_stats)
        except Exception:
            log.exception("telemetry sampling failed")
            return
        if not self.enabled or self._send is None:
            return
        self.last_payload = stats
        self._send(
            Frame(
                msg_type=int(MsgType.TELEMETRY),
                channel=int(Channel.TELEMETRY),
                payload=json.dumps(stats).encode("utf-8"),
            )
        )

    def handle_frame(self, frame: Frame, addr=None) -> None:
        pass
