"""Measure the second-monitor capture pipeline: DXGI duplication vs GDI.

Runs three passes over ``grab_display`` (the exact call the mirror makes) with
the JPEG encode from ``MonitorStreamPlugin`` folded into the timing, so the
reported fps is what the phone would really get:

* static desktop  - nothing changes, the loop should skip the encode entirely;
* drawing desktop - the virtual head is repainted continuously;
* static again    - the camera is warm, only the idle path should run.
"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "desktop"))

from southbridged.platform_io.display import grab_display, list_displays
from southbridged.plugins.monitor_stream import MonitorStreamPlugin

DEVICE = "\\\\.\\DISPLAY41"
BOUNDS = (1920, 0, 3840, 1080)


def _scribble(stop_at: float) -> None:
    """Paint changing colours on the virtual head so DDA has new frames."""
    gdi32 = ctypes.windll.gdi32
    user32 = ctypes.windll.user32
    gdi32.CreateDCW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p,
    ]
    gdi32.CreateDCW.restype = wintypes.HDC
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    gdi32.CreateSolidBrush.argtypes = [wintypes.DWORD]
    gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
    gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
    gdi32.DeleteObject.restype = wintypes.BOOL
    user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
    user32.FillRect.restype = ctypes.c_int
    dc = gdi32.CreateDCW(DEVICE, None, None, None)
    if not dc:
        print(f"  (could not open a DC on {DEVICE})", flush=True)
        return
    step = 0
    try:
        while time.monotonic() < stop_at:
            step += 1
            brush = gdi32.CreateSolidBrush(0x000000FF | ((step * 3) & 0x00FF00))
            rect = wintypes.RECT(step % 1280, step % 720, step % 1280 + 640, step % 720 + 480)
            user32.FillRect(dc, ctypes.byref(rect), brush)
            gdi32.DeleteObject(brush)
            time.sleep(0.008)
    finally:
        gdi32.DeleteDC(dc)


def run(label: str, seconds: float, draw: bool, encoder: MonitorStreamPlugin) -> None:
    print(f"--- {label} ---", flush=True)
    timings: list[float] = []
    kinds: dict[str, int] = {}
    payload_bytes = 0
    if draw:
        deadline = time.monotonic() + seconds
        threading.Thread(target=_scribble, args=(deadline,), daemon=True).start()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        started = time.perf_counter()
        kind, image = grab_display(DEVICE, BOUNDS, 4096, with_cursor=True)
        if image is not None:
            payload_bytes += len(encoder._encode(image))
        timings.append((time.perf_counter() - started) * 1000)
        kinds[kind] = kinds.get(kind, 0) + 1
    timings.sort()
    total = len(timings)
    rendered = kinds.get("duplication", 0) + kinds.get("gdi", 0)
    print(f"  calls={total} kinds={kinds} bytes={payload_bytes}", flush=True)
    print(
        f"  per-call ms: median={timings[total // 2]:.2f} "
        f"p90={timings[int(total * 0.9)]:.2f} min={timings[0]:.2f} max={timings[-1]:.2f}",
        flush=True,
    )
    print(f"  rendered in {seconds}s -> {rendered / seconds:.1f} frames/s", flush=True)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for display in list_displays():
        print(f"{display.device} bounds={display.bounds} primary={display.primary}", flush=True)
    encoder = MonitorStreamPlugin()
    run("static desktop", 2.0, draw=False, encoder=encoder)
    run("drawing desktop", 3.0, draw=True, encoder=encoder)
    run("static again (warm camera)", 1.0, draw=False, encoder=encoder)
