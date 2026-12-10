"""Measure the real capture -> encode ceiling for the second monitor.

Paints motion onto the virtual head (a window shuttling across it so the
compositor really has frames to duplicate), then times grab_display() + the
plugin's JPEG encode.  Run while the daemon has no mirror running:

    python tests\\bench_ceiling.py
"""

from __future__ import annotations

import ctypes
import logging
import statistics
import threading
import time
from ctypes import wintypes

from southbridged.platform_io import display as display_mod
from southbridged.platform_io import duplication
from southbridged.platform_io.display import grab_display, pick_display
from southbridged.plugins.monitor_stream import MonitorStreamPlugin

SECONDS = 12.0

_WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_longlong, wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM
)


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", ctypes.c_uint),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


def _def_wndproc(hwnd, msg, wparam, lparam):
    return ctypes.windll.user32.DefWindowProcW(hwnd, msg, wparam, lparam)


ctypes.windll.user32.DefWindowProcW.argtypes = [
    wintypes.HWND,
    ctypes.c_uint,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
ctypes.windll.user32.DefWindowProcW.restype = ctypes.c_longlong


def shuffle(stop: threading.Event, bounds: tuple[int, int, int, int]) -> None:
    """Shuttle a filled window over the virtual head to force composition."""
    user32 = ctypes.windll.user32
    left, top, right_edge, _bottom = bounds
    x_start = left + 150
    x_end = max(x_start + 1, right_edge - 670)
    y = top + 250
    wndproc = _WNDPROC(_def_wndproc)
    wc = _WNDCLASSW()
    wc.style = 0
    wc.lpfnWndProc = wndproc
    wc.hInstance = ctypes.windll.kernel32.GetModuleHandleW(None)
    user32.LoadCursorW.restype = wintypes.HANDLE
    wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))  # IDC_ARROW
    wc.hbrBackground = ctypes.windll.gdi32.CreateSolidBrush(0x00CC8844)
    wc.lpszClassName = "SouthbridgeFpsProbe"
    if not user32.RegisterClassW(ctypes.byref(wc)):
        return
    hwnd = user32.CreateWindowExW(
        0x00000008,  # WS_EX_TOPMOST
        "SouthbridgeFpsProbe",
        "fps probe",
        0x80000000,  # WS_POPUP
        x_start, y, 520, 300,
        None, None, wc.hInstance, None,
    )
    if not hwnd:
        return
    user32.ShowWindow(hwnd, 5)  # SW_SHOW
    right = False
    while not stop.is_set():
        x = x_end if right else x_start
        right = not right
        user32.MoveWindow(hwnd, x, y, 520, 300, True)
        time.sleep(0.008)
    user32.DestroyWindow(hwnd)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    plugin = MonitorStreamPlugin(enabled=True)
    target = pick_display("")
    if target is None:
        raise SystemExit("no virtual display attached")
    device, bounds = target.device, target.bounds
    print(f"display            {device} bounds={bounds}")

    stop = threading.Event()
    thread = threading.Thread(target=shuffle, args=(stop, bounds), daemon=True)
    thread.start()

    time.sleep(1.0)  # let duplication open and the window start moving
    loops = 0
    kinds: dict[str, int] = {}
    encode_ms: list[float] = []
    changed = 0
    last_payload = b""
    started = time.monotonic()
    while time.monotonic() - started < SECONDS:
        kind, image = grab_display(device, bounds, plugin.max_width, with_cursor=True)
        kinds[kind] = kinds.get(kind, 0) + 1
        if image is not None:
            t1 = time.perf_counter()
            payload = plugin._encode(image)
            encode_ms.append((time.perf_counter() - t1) * 1000.0)
            if payload != last_payload:
                changed += 1
                last_payload = payload
        loops += 1
        if kind == "idle":
            time.sleep(0.002)  # what the plugin does between polls

    elapsed = time.monotonic() - started
    stop.set()
    thread.join(timeout=2)
    duplication.release()

    print(f"elapsed            {elapsed:.1f}s")
    print(f"loop iterations    {loops}  ({loops / elapsed:.1f}/s)")
    print(f"frame kinds        {kinds}")
    print(f"changed payloads   {changed}  ({changed / elapsed:.1f} fps)")
    if encode_ms:
        ordered = sorted(encode_ms)
        p95 = ordered[max(0, int(len(ordered) * 0.95) - 1)]
        print(
            f"encode ms          mean={statistics.mean(encode_ms):.1f}  "
            f"p95={p95:.1f}  max={ordered[-1]:.1f}"
        )
    print(f"last error         {plugin.last_error!r}")
    print(f"pointer seen       {display_mod._pointer_seen}")


if __name__ == "__main__":
    main()
