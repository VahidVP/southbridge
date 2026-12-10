from __future__ import annotations

import ctypes
import logging
import os
from ctypes import wintypes
from dataclasses import dataclass

log = logging.getLogger("southbridge.platform.display")

# Adapter names that mean "this head of desktop is not a physical monitor".
VIRTUAL_HINTS = ("virtual", "parsec", "vdd", "indirect", "spacedesk", "remote")

MONITORINFOF_PRIMARY = 0x00000001


@dataclass
class Display:
    device: str  # e.g. "\\.\DISPLAY3"
    bounds: tuple[int, int, int, int]  # left, top, right, bottom in desktop coordinates
    adapter: str  # display adapter string, e.g. "Parsec Virtual Display Adapter"
    primary: bool

    @property
    def width(self) -> int:
        return self.bounds[2] - self.bounds[0]

    @property
    def height(self) -> int:
        return self.bounds[3] - self.bounds[1]

    @property
    def is_virtual(self) -> bool:
        name = self.adapter.lower()
        return any(hint in name for hint in VIRTUAL_HINTS)


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


class _DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("DeviceName", wintypes.WCHAR * 32),
        ("DeviceString", wintypes.WCHAR * 128),
        ("StateFlags", wintypes.DWORD),
        ("DeviceID", wintypes.WCHAR * 128),
        ("DeviceKey", wintypes.WCHAR * 128),
    ]


if os.name == "nt":
    # These two are bound at import because dxcam calls them too: it passes
    # its own structures (and a NULL device as int 0), so the prototypes must
    # stay open enough for both callers instead of being pinned per call site.
    _shared_user32 = ctypes.windll.user32
    _shared_user32.EnumDisplayDevicesW.restype = wintypes.BOOL
    _shared_user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _shared_user32.GetMonitorInfoW.restype = wintypes.BOOL
    del _shared_user32


def _adapter_names() -> dict[str, str]:
    user32 = ctypes.windll.user32
    # No argtypes on the shared prototype: dxcam maps DXGI outputs through the
    # very same function, passing a NULL device as int 0 and its own
    # DISPLAY_DEVICE structure, so pinning one here makes the other's calls
    # raise.  ctypes' default conversions handle ours (None, byref, int).
    user32.EnumDisplayDevicesW.restype = wintypes.BOOL
    adapters: dict[str, str] = {}
    for index in range(64):
        device = _DISPLAY_DEVICEW()
        device.cb = ctypes.sizeof(_DISPLAY_DEVICEW)
        if not user32.EnumDisplayDevicesW(None, index, ctypes.byref(device), 0):
            break
        adapters[device.DeviceName] = device.DeviceString
    return adapters


def list_displays() -> list[Display]:
    """Return every display attached to the desktop, in desktop coordinates."""
    if os.name != "nt":
        return []
    user32 = ctypes.windll.user32
    # ``c_void_p`` (not ``POINTER(_MONITORINFO)``): dxcam calls this through
    # the same prototype with its own structure and an int monitor handle.
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.EnumDisplayMonitors.argtypes = [
        wintypes.HMONITOR,
        wintypes.LPRECT,
        ctypes.c_void_p,
        wintypes.LPARAM,
    ]
    user32.EnumDisplayMonitors.restype = wintypes.BOOL

    adapters = _adapter_names()
    found: dict[str, Display] = {}
    monitor_proc = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        wintypes.LPARAM,
    )

    def _on_monitor(hmonitor, hdc, lprect, lparam):
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            rect = info.rcMonitor
            found[info.szDevice] = Display(
                device=info.szDevice,
                bounds=(rect.left, rect.top, rect.right, rect.bottom),
                adapter=adapters.get(info.szDevice, ""),
                primary=bool(info.dwFlags & MONITORINFOF_PRIMARY),
            )
        return True

    callback = monitor_proc(_on_monitor)
    user32.EnumDisplayMonitors(None, None, callback, 0)
    return list(found.values())


def pick_display(device: str = "") -> Display | None:
    r"""Pick the display the phone should mirror.

    ``device`` (e.g. ``\\.\DISPLAY3``) wins when it is attached; otherwise the
    first virtual head is preferred, then the secondary monitor, then primary.
    """
    displays = list_displays()
    if not displays:
        return None
    if device:
        for display in displays:
            if display.device.lower() == device.lower():
                return display
        log.warning("configured display %s is not attached", device)
        return None
    for display in displays:
        if display.is_virtual:
            return display
    for display in displays:
        if not display.primary:
            return display
    return displays[0]


# --------------------------------------------------------------------------
# Screen capture with the mouse pointer composited in.
# --------------------------------------------------------------------------

_SRCCOPY = 0x00CC0020
_STRETCH_DEFCOLORONCOLOR = 3
_DI_NORMAL = 0x3
_BI_RGB = 0
_DIB_RGB_COLORS = 0
_CURSOR_SHOWING = 0x00000001


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAP(ctypes.Structure):
    _fields_ = [
        ("bmType", ctypes.c_long),
        ("bmWidth", ctypes.c_long),
        ("bmHeight", ctypes.c_long),
        ("bmWidthBytes", ctypes.c_long),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", ctypes.c_void_p),
    ]


class _CURSORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hCursor", wintypes.HANDLE),
        ("ptScreenPos", wintypes.POINT),
    ]


class _ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


_gdi_ready = False


def _gdi():
    """Bind the Win32 signatures used by the capture path (once)."""
    global _gdi_ready
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    if not _gdi_ready:
        _gdi_ready = True
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.ReleaseDC.restype = ctypes.c_int
        user32.GetCursorInfo.argtypes = [ctypes.POINTER(_CURSORINFO)]
        user32.GetCursorInfo.restype = wintypes.BOOL
        user32.GetIconInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ICONINFO)]
        user32.GetIconInfo.restype = wintypes.BOOL
        user32.DrawIconEx.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.HANDLE,
            ctypes.c_int, ctypes.c_int, wintypes.UINT, wintypes.HBRUSH, wintypes.UINT,
        ]
        user32.DrawIconEx.restype = wintypes.BOOL
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateDIBSection.argtypes = [
            wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
        ]
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
        gdi32.SelectObject.restype = wintypes.HANDLE
        gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.DeleteDC.restype = wintypes.BOOL
        gdi32.BitBlt.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
        ]
        gdi32.BitBlt.restype = wintypes.BOOL
        gdi32.StretchBlt.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.DWORD,
        ]
        gdi32.StretchBlt.restype = wintypes.BOOL
        gdi32.SetStretchBltMode.argtypes = [wintypes.HDC, ctypes.c_int]
        gdi32.SetStretchBltMode.restype = ctypes.c_int
        gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
        gdi32.GetObjectW.restype = ctypes.c_int
    return user32, gdi32


def _cursor_metrics(user32, gdi32, hcursor) -> tuple[int, int, int, int] | None:
    """Width, height and hotspot of a cursor, in device pixels."""
    info = _ICONINFO()
    if not user32.GetIconInfo(hcursor, ctypes.byref(info)):
        return None
    try:
        bitmap = _BITMAP()
        handle = info.hbmColor if info.hbmColor else info.hbmMask
        if not handle or not gdi32.GetObjectW(handle, ctypes.sizeof(_BITMAP), ctypes.byref(bitmap)):
            return None
        height = bitmap.bmHeight
        if not info.hbmColor and height >= bitmap.bmWidth * 2:
            height //= 2  # monochrome cursors stack the AND and XOR masks
        return max(1, bitmap.bmWidth), max(1, height), int(info.xHotspot), int(info.yHotspot)
    finally:
        if info.hbmColor:
            gdi32.DeleteObject(info.hbmColor)
        if info.hbmMask:
            gdi32.DeleteObject(info.hbmMask)


class _Surface:
    """One reusable GDI capture surface (screen DC + memory DC + 24bpp DIB).

    Creating the DIB every frame costs megabytes of churn, so the surface is
    cached per capture size and only rebuilt when the bounds or the output
    size change.  24bpp keeps the round trip at 3 bytes per pixel and lets the
    copy be handed to PIL as a plain BGR row, which is far cheaper than
    swizzling a 32bpp buffer.
    """

    def __init__(self, bounds: tuple[int, int, int, int], out_w: int, out_h: int) -> None:
        self.key = (bounds, out_w, out_h)
        self.stride = (out_w * 3 + 3) & ~3
        self.hdc = None
        self.mem_dc = None
        self.bitmap = None
        self.previous = None
        self.bits = 0
        user32, gdi32 = _gdi()
        self.hdc = user32.GetDC(None)
        if not self.hdc:
            return
        self.mem_dc = gdi32.CreateCompatibleDC(self.hdc)
        header = _BITMAPINFOHEADER()
        header.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        header.biWidth = out_w
        header.biHeight = -out_h  # top-down
        header.biPlanes = 1
        header.biBitCount = 24
        header.biCompression = _BI_RGB
        header.biSizeImage = self.stride * out_h
        bits = ctypes.c_void_p()
        self.bitmap = gdi32.CreateDIBSection(
            self.hdc, ctypes.byref(header), _DIB_RGB_COLORS, ctypes.byref(bits), None, 0
        )
        if not self.bitmap or not bits:
            self.close()
            return
        self.bits = bits.value
        self.previous = gdi32.SelectObject(self.mem_dc, self.bitmap)

    @property
    def ok(self) -> bool:
        return bool(self.hdc and self.mem_dc and self.bitmap and self.bits)

    def close(self) -> None:
        user32, gdi32 = _gdi()
        if self.mem_dc and self.previous:
            gdi32.SelectObject(self.mem_dc, self.previous)
            self.previous = None
        if self.mem_dc:
            gdi32.DeleteDC(self.mem_dc)
            self.mem_dc = None
        if self.bitmap:
            gdi32.DeleteObject(self.bitmap)
            self.bitmap = None
        if self.hdc:
            user32.ReleaseDC(None, self.hdc)
            self.hdc = None
        self.bits = 0


_surface: _Surface | None = None


def _surface_for(bounds, out_w: int, out_h: int) -> _Surface | None:
    global _surface
    key = (bounds, out_w, out_h)
    if _surface is not None and _surface.key == key:
        return _surface
    stale = _surface
    _surface = None
    if stale is not None:
        stale.close()
    candidate = _Surface(bounds, out_w, out_h)
    if not candidate.ok:
        candidate.close()
        return None
    _surface = candidate
    return candidate


def _drop_surface() -> None:
    """Forget the cached surface so the next capture rebuilds it."""
    global _surface
    stale = _surface
    _surface = None
    if stale is not None:
        stale.close()


def _capture_windows(bounds, out_width, with_cursor):
    """Capture ``bounds`` through GDI, optionally stamping the cursor on top.

    Returns an RGB PIL image or ``None`` when the capture cannot be set up.
    """
    from PIL import Image

    left, top, right, bottom = bounds
    src_w = right - left
    src_h = bottom - top
    if src_w <= 0 or src_h <= 0:
        return None
    out_w = max(1, min(int(out_width), src_w))
    out_h = max(1, round(src_h * out_w / src_w))

    user32, gdi32 = _gdi()
    surface = _surface_for(bounds, out_w, out_h)
    if surface is None:
        return None
    scale = out_w / src_w
    try:
        if abs(scale - 1.0) < 1e-6:
            drawn = gdi32.BitBlt(surface.mem_dc, 0, 0, out_w, out_h, surface.hdc, left, top, _SRCCOPY)
        else:
            gdi32.SetStretchBltMode(surface.mem_dc, _STRETCH_DEFCOLORONCOLOR)
            drawn = gdi32.StretchBlt(
                surface.mem_dc, 0, 0, out_w, out_h, surface.hdc, left, top, src_w, src_h, _SRCCOPY
            )
        if not drawn:
            # The head went away (mode change / unplug): rebuild next call.
            _drop_surface()
            return None
        if with_cursor:
            _stamp_cursor(user32, gdi32, surface.mem_dc, left, top, out_w, src_w)
        data = ctypes.string_at(surface.bits, surface.stride * out_h)
    except OSError:
        return None
    return Image.frombytes("RGB", (out_w, out_h), data, "raw", "BGR", surface.stride, 1)


def _stamp_cursor(user32, gdi32, mem_dc, left, top, out_w, src_w) -> None:
    cursor = _CURSORINFO()
    cursor.cbSize = ctypes.sizeof(_CURSORINFO)
    if not user32.GetCursorInfo(ctypes.byref(cursor)):
        return
    if not cursor.flags & _CURSOR_SHOWING or not cursor.hCursor:
        return
    metrics = _cursor_metrics(user32, gdi32, cursor.hCursor)
    if metrics is None:
        return
    width, height, hot_x, hot_y = metrics
    scale = out_w / src_w
    x = round((cursor.ptScreenPos.x - left) * scale) - round(hot_x * scale)
    y = round((cursor.ptScreenPos.y - top) * scale) - round(hot_y * scale)
    user32.DrawIconEx(
        mem_dc, x, y, cursor.hCursor,
        max(1, round(width * scale)), max(1, round(height * scale)),
        0, 0, _DI_NORMAL,
    )


def capture_bounds(bounds, width: int = 1280, with_cursor: bool = True):
    """Grab ``bounds`` (desktop coordinates) as an RGB PIL image.

    The mouse pointer is composited into the image (``ImageGrab`` cannot do
    that) and the capture happens straight at the output size, which is both
    faster and cheaper to encode than grabbing full resolution and resizing.
    """
    if os.name == "nt":
        try:
            image = _capture_windows(bounds, width, with_cursor)
            if image is not None:
                return image
        except Exception as exc:  # pragma: no cover - defensive GDI fallback
            log.warning("direct screen capture failed, falling back to ImageGrab: %s", exc)
    from PIL import ImageGrab

    return ImageGrab.grab(bbox=bounds, all_screens=True)


# --------------------------------------------------------------------------
# DXGI desktop duplication: the fast path for the second monitor.
# --------------------------------------------------------------------------

_pointer_seen: tuple[int, int, int] | None = None


def _pointer_state(user32) -> tuple[int, int, int] | None:
    """Position and handle of the visible pointer, or ``None`` when hidden."""
    cursor = _CURSORINFO()
    cursor.cbSize = ctypes.sizeof(_CURSORINFO)
    if not user32.GetCursorInfo(ctypes.byref(cursor)):
        return None
    if not cursor.flags & _CURSOR_SHOWING or not cursor.hCursor:
        return None
    return int(cursor.ptScreenPos.x), int(cursor.ptScreenPos.y), int(cursor.hCursor or 0)


def current_pointer(bounds) -> tuple[float, float] | None:
    """Pointer position normalized inside ``bounds``, or ``None`` when hidden.

    The mirror keeps the pointer out of the JPEG entirely - the phone draws
    its own sprite from this value - so moving the mouse costs one 8-byte
    message instead of a re-encoded screen.  A cursor stamped into the frame
    changed every byte on each move, which both burned the encode budget and,
    once the result crossed the byte budget, dragged the ladder down to a
    shrunken frame the phone then blew back up (the blur that came and went
    with pointer movement).
    """
    if os.name != "nt":
        return None
    state = _pointer_state(ctypes.windll.user32)
    if state is None:
        return None
    x, y, _ = state
    left, top, right, bottom = bounds
    if x < left or x >= right or y < top or y >= bottom:
        return None
    return (x - left) / (right - left), (y - top) / (bottom - top)


class _CursorDIB:
    """A reusable 32bpp DIB used to composite the pointer into numpy frames.

    ``DrawIconEx`` only knows how to apply the AND/XOR mask and the icon alpha
    in a GDI context, so the region around the pointer is copied into this
    scratch DIB, drawn on, and copied back into the frame.
    """

    def __init__(self) -> None:
        self.hdc = None
        self.mem_dc = None
        self.bitmap = None
        self.previous = None
        self.bits = 0
        self.width = 0
        self.height = 0

    def ensure(self, width: int, height: int) -> bool:
        user32, gdi32 = _gdi()
        if not self.hdc:
            self.hdc = user32.GetDC(None)
            if not self.hdc:
                return False
        if self.bits and self.width >= width and self.height >= height:
            return True
        if self.bitmap:
            if self.mem_dc and self.previous:
                gdi32.SelectObject(self.mem_dc, self.previous)
                self.previous = None
            gdi32.DeleteObject(self.bitmap)
            self.bitmap = None
        if not self.mem_dc:
            self.mem_dc = gdi32.CreateCompatibleDC(self.hdc)
            if not self.mem_dc:
                return False
        header = _BITMAPINFOHEADER()
        header.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        header.biWidth = width
        header.biHeight = -height  # top-down
        header.biPlanes = 1
        header.biBitCount = 32
        header.biCompression = _BI_RGB
        header.biSizeImage = width * height * 4
        bits = ctypes.c_void_p()
        bitmap = gdi32.CreateDIBSection(
            self.hdc, ctypes.byref(header), _DIB_RGB_COLORS, ctypes.byref(bits), None, 0
        )
        if not bitmap or not bits:
            if bitmap:
                gdi32.DeleteObject(bitmap)
            return False
        previous = gdi32.SelectObject(self.mem_dc, bitmap)
        if self.previous:
            gdi32.SelectObject(self.mem_dc, self.previous)
        self.bitmap, self.previous = bitmap, previous
        self.bits, self.width, self.height = bits.value, width, height
        return True

    def close(self) -> None:
        user32, gdi32 = _gdi()
        if self.mem_dc and self.previous:
            gdi32.SelectObject(self.mem_dc, self.previous)
            self.previous = None
        if self.mem_dc:
            gdi32.DeleteDC(self.mem_dc)
            self.mem_dc = None
        if self.bitmap:
            gdi32.DeleteObject(self.bitmap)
            self.bitmap = None
        if self.hdc:
            user32.ReleaseDC(None, self.hdc)
            self.hdc = None
        self.bits = 0
        self.width = self.height = 0


_cursor_dib = _CursorDIB()


def _stamp_cursor_array(frame, bounds) -> None:
    """Composite the pointer into an RGB numpy frame captured from ``bounds``."""
    try:
        import numpy as np
    except Exception:  # pragma: no cover - numpy ships with the Windows extra
        return
    user32, gdi32 = _gdi()
    state = _pointer_state(user32)
    if state is None:
        return
    px, py, hcursor = state
    left, top, right, _bottom = bounds
    src_w = max(1, right - left)
    metrics = _cursor_metrics(user32, gdi32, hcursor)
    if metrics is None:
        return
    width, height, hot_x, hot_y = metrics
    scale = frame.shape[1] / src_w
    x = round((px - left) * scale) - round(hot_x * scale)
    y = round((py - top) * scale) - round(hot_y * scale)
    iw = max(1, round(width * scale))
    ih = max(1, round(height * scale))
    frame_h, frame_w = frame.shape[0], frame.shape[1]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(frame_w, x + iw), min(frame_h, y + ih)
    if x1 <= x0 or y1 <= y0:
        return  # the pointer lives on another display
    region = frame[y0:y1, x0:x1]
    if region.strides[1] != 3 or region.strides[2] != 1:
        return
    if not _cursor_dib.ensure(x1 - x0, y1 - y0):
        return
    size = (y1 - y0) * (x1 - x0) * 4
    view = np.frombuffer((ctypes.c_char * size).from_address(_cursor_dib.bits), np.uint8)
    view = view.reshape((y1 - y0, x1 - x0, 4))
    view[..., 0] = region[..., 2]
    view[..., 1] = region[..., 1]
    view[..., 2] = region[..., 0]
    view[..., 3] = 255
    user32.DrawIconEx(
        _cursor_dib.mem_dc, x - x0, y - y0, hcursor, iw, ih, 0, 0, _DI_NORMAL
    )
    region[..., 0] = view[..., 2]
    region[..., 1] = view[..., 1]
    region[..., 2] = view[..., 0]


def shrink_image(image, out_w: int):
    """Scale ``image`` down to ``out_w`` pixels wide.

    The integer part scales with ``reduce()`` - a true block average that
    keeps 10-11 px UI text readable for ~3 ms - and whatever is left of a
    non-integer ratio (1920 -> 1280 being the common one) is resized with a
    BOX filter at ~17 ms.  Point-sampling that remainder costs the same 3 ms
    but drops whole pixel columns: small text stayed unreadable through the
    1280 px motion fix, because the shred is what the user was looking at.
    The motion loop spends the extra ~14 ms for it - measured in
    tests/bench_legibility.py, where NEAREST reads ragged and BOX reads.
    """
    from PIL import Image

    if image.width <= out_w:
        return image
    factor = image.width // out_w
    if factor >= 2:
        image = image.reduce(factor)
    if image.width != out_w:
        image = image.resize(
            (out_w, max(1, round(image.height * out_w / image.width))),
            Image.Resampling.BOX,
        )
    return image


def grab_display(device: str, bounds, width: int = 1280, with_cursor: bool = True):
    """Capture ``bounds`` with desktop duplication when it can be used.

    Returns ``(kind, image)``:

    * ``("duplication", image)`` - DXGI duplicated a fresh frame (or one the
      pointer just moved on top of);
    * ``("idle", None)`` - nothing changed since the last frame, so the caller
      can skip the encode and the send entirely;
    * ``("gdi", image)`` - duplication is unavailable for this display and the
      frame came from the slow GDI path.

    Desktop duplication is what makes 60 fps possible: GDI tops out around 15
    fps for a 1080p head because a full-screen ``BitBlt`` alone costs ~20 ms.
    """
    global _pointer_seen
    if os.name == "nt" and device:
        try:
            from .duplication import take_frame

            taken = take_frame(device)
        except Exception as exc:  # pragma: no cover - defensive GDI fallback
            log.warning("desktop duplication failed, using GDI: %s", exc)
            taken = None
        if taken is not None:
            fresh, frame = taken
            state = _pointer_state(ctypes.windll.user32) if with_cursor else None
            moved = with_cursor and state != _pointer_seen
            _pointer_seen = state
            if frame is None:
                return "idle", None
            if not fresh and not moved:
                return "idle", None
            if moved:
                _stamp_cursor_array(frame, bounds)
            from PIL import Image

            image = Image.fromarray(frame)
            out_w = max(1, min(int(width), bounds[2] - bounds[0]))
            if image.width != out_w:
                image = shrink_image(image, out_w)
            return "duplication", image
    return "gdi", capture_bounds(bounds, width, with_cursor)


# --------------------------------------------------------------------------
# Keeping the pointer off idle virtual displays.
# --------------------------------------------------------------------------

_clip_applied = False


def physical_display_rect() -> tuple[int, int, int, int] | None:
    """Bounding box of the real displays, but only when a virtual one exists."""
    if os.name != "nt":
        return None
    displays = list_displays()
    if not displays or not any(d.is_virtual for d in displays):
        return None
    physical = [d for d in displays if not d.is_virtual]
    if not physical:
        return None
    left = min(d.bounds[0] for d in physical)
    top = min(d.bounds[1] for d in physical)
    right = max(d.bounds[2] for d in physical)
    bottom = max(d.bounds[3] for d in physical)
    return left, top, right, bottom


def constrain_cursor_to_physical() -> bool:
    """Clip the pointer to the real displays so it cannot wander off-screen."""
    global _clip_applied
    rect = physical_display_rect()
    if rect is None:
        return False
    if os.name != "nt":
        return False
    box = wintypes.RECT(rect[0], rect[1], rect[2], rect[3])
    user32 = ctypes.windll.user32
    user32.ClipCursor.argtypes = [ctypes.POINTER(wintypes.RECT)]
    if not user32.ClipCursor(ctypes.byref(box)):
        return False
    _clip_applied = True
    point = wintypes.POINT(0, 0)
    user32.GetCursorPos(ctypes.byref(point))
    if not (rect[0] <= point.x < rect[2] and rect[1] <= point.y < rect[3]):
        _clamp_to(rect, user32, point)
    log.debug("cursor clipped to %s", rect)
    return True


def _clamp_to(rect: tuple[int, int, int, int], user32, point) -> None:
    """Slide the pointer back inside ``rect`` (instead of yanking it to center)."""
    x = min(max(point.x, rect[0]), max(rect[0], rect[2] - 1))
    y = min(max(point.y, rect[1]), max(rect[1], rect[3] - 1))
    user32.SetCursorPos(x, y)


def ensure_cursor_constraint() -> bool:
    """Re-assert the physical-display clip after the mirror went idle.

    Windows treats ``ClipCursor`` as global state, so a game, a recorder, a
    UAC prompt or the desktop shell itself can silently release the clip we
    applied when the second monitor stopped.  The daemon calls this from its
    tick loop while the mirror is off, which both restores a lost clip and
    pulls the pointer back when it has already escaped onto the virtual head.
    """
    if os.name != "nt":
        return False
    rect = physical_display_rect()
    if rect is None:
        return False
    user32 = ctypes.windll.user32
    user32.GetClipCursor.argtypes = [ctypes.POINTER(wintypes.RECT)]
    user32.GetClipCursor.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    box = wintypes.RECT()
    clipped = bool(user32.GetClipCursor(ctypes.byref(box))) and (
        box.left, box.top, box.right, box.bottom
    ) == rect
    point = wintypes.POINT(0, 0)
    escaped = bool(user32.GetCursorPos(ctypes.byref(point))) and not (
        rect[0] <= point.x < rect[2] and rect[1] <= point.y < rect[3]
    )
    if clipped and not escaped:
        return True
    if escaped:
        # Slide it back to the nearest physical edge instead of the centre.
        _clamp_to(rect, user32, point)
    if not clipped:
        log.debug("cursor clip was lost, re-applying %s", rect)
        return constrain_cursor_to_physical()
    return True


def release_cursor_constraint() -> bool:
    """Undo :func:`constrain_cursor_to_physical`."""
    global _clip_applied
    if os.name != "nt":
        return False
    user32 = ctypes.windll.user32
    user32.ClipCursor.argtypes = [ctypes.POINTER(wintypes.RECT)]
    user32.ClipCursor(None)
    _clip_applied = False
    return True


def return_cursor_to_physical() -> None:
    """Warp the pointer back to a real display when it was left on a virtual one."""
    if os.name != "nt":
        return
    rect = physical_display_rect()
    if rect is None:
        return
    user32 = ctypes.windll.user32
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    point = wintypes.POINT(0, 0)
    if not user32.GetCursorPos(ctypes.byref(point)):
        return
    if rect[0] <= point.x < rect[2] and rect[1] <= point.y < rect[3]:
        return
    _clamp_to(rect, user32, point)


# --------------------------------------------------------------------------
# Virtual display lifecycle: give the desktop a second monitor on demand and
# take it back out when nobody is watching.
#
# Windows exposes two toolkits for this.  ChangeDisplaySettingsExW can set a
# mode on a *connected* head but refuses (-1, BADMODE) to wake one that is
# out of the desktop, and pnputil device enable/disable needs elevation the
# daemon does not have.  The Connect-and-Configure (CCD) API works for both
# directions at medium integrity: attach rebuilds the topology with the head
# included, detach drops its path and saves the shorter topology so the head
# stays out of Display Settings until somebody asks for it again.
# --------------------------------------------------------------------------

# Casting-style virtual adapters that are never ours to remove (Parsec etc.);
# the head southbridge owns matches VIRTUAL_HINTS without any of these.
_OTHER_VIRTUAL_HINTS = ("parsec", "spacedesk", "indirect", "remote", "anydesk", "teamviewer")

_DISPLAY_DEVICE_ATTACHED = 0x1  # StateFlags: head of the current desktop

_QDC_ALL_PATHS = 0x00000001
_QDC_ONLY_ACTIVE_PATHS = 0x00000002
_PATH_ACTIVE = 0x00000001
_SDC_USE_SUPPLIED_DISPLAY_CONFIG = 0x00000020
_SDC_APPLY = 0x00000080
_SDC_SAVE_TO_DATABASE = 0x00000200
_SDC_ALLOW_CHANGES = 0x00000400
_MODE_SOURCE = 1
_MODE_TARGET = 2
_DEVICE_INFO_GET_SOURCE_NAME = 1
_INVALID_INDEX = 0xFFFFFFFF


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", wintypes.DWORD), ("Denominator", wintypes.DWORD)]


class _PATH_SOURCE_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterLuid", _LUID),
        ("id", wintypes.DWORD),
        ("modeInfoIdx", wintypes.DWORD),
        ("statusFlags", wintypes.DWORD),
    ]


class _PATH_TARGET_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterLuid", _LUID),
        ("id", wintypes.DWORD),
        ("modeInfoIdx", wintypes.DWORD),
        ("outputTechnology", wintypes.DWORD),
        ("rotation", wintypes.DWORD),
        ("scaling", wintypes.DWORD),
        ("refreshRate", _RATIONAL),
        ("scanLineOrdering", wintypes.DWORD),
        ("targetAvailable", wintypes.BOOL),
        ("statusFlags", wintypes.DWORD),
    ]


class _PATH_INFO(ctypes.Structure):
    _fields_ = [
        ("sourceInfo", _PATH_SOURCE_INFO),
        ("targetInfo", _PATH_TARGET_INFO),
        ("flags", wintypes.DWORD),
    ]


class _REGION2D(ctypes.Structure):
    _fields_ = [("cx", wintypes.DWORD), ("cy", wintypes.DWORD)]


class _VIDEO_SIGNAL_INFO(ctypes.Structure):
    # 48 bytes: the mode entry is 64 on this SDK (4+4+LUID header plus this),
    # which is what QueryDisplayConfig hands back and what SetDisplayConfig
    # takes - pixel rate, sync frequencies, active/total size, standard,
    # scaling.
    _fields_ = [
        ("pixelRate", ctypes.c_uint64),
        ("hSyncFreq", _RATIONAL),
        ("vSyncFreq", _RATIONAL),
        ("activeSize", _REGION2D),
        ("totalSize", _REGION2D),
        ("videoStandard", wintypes.DWORD),
        ("scaling", wintypes.DWORD),
    ]


class _MODE_INFO(ctypes.Structure):
    class _Union(ctypes.Union):
        _fields_ = [("raw", ctypes.c_byte * 48)]

    _fields_ = [
        ("infoType", wintypes.DWORD),
        ("id", wintypes.DWORD),
        ("adapterLuid", _LUID),
        ("u", _Union),
    ]


class _SOURCE_DEVICE_NAME(ctypes.Structure):
    _fields_ = [
        ("headerType", wintypes.DWORD),
        ("headerSize", wintypes.DWORD),
        ("headerAdapterLuid", _LUID),
        ("headerId", wintypes.DWORD),
        ("outputDeviceName", wintypes.WCHAR * 32),
    ]


def _display_devices() -> list[tuple[str, str, int]]:
    """Every enumerated display device: name, adapter string, StateFlags."""
    if os.name != "nt":
        return []
    user32 = ctypes.windll.user32
    user32.EnumDisplayDevicesW.restype = wintypes.BOOL
    found: list[tuple[str, str, int]] = []
    for index in range(64):
        device = _DISPLAY_DEVICEW()
        device.cb = ctypes.sizeof(_DISPLAY_DEVICEW)
        if not user32.EnumDisplayDevicesW(None, index, ctypes.byref(device), 0):
            break
        found.append((device.DeviceName, device.DeviceString, int(device.StateFlags)))
    return found


def mirror_head_device() -> str:
    """The virtual head southbridge manages, attached or not (``""`` if none).

    Casting-style adapters are skipped even though they match
    ``VIRTUAL_HINTS``: detaching someone else's Parsec session would be a
    bug, not a cleanup.  When several candidates exist the attached one
    wins, because that is the one whose path the CCD calls need.
    """
    inactive = ""
    for name, adapter, flags in _display_devices():
        low = adapter.lower()
        if not any(hint in low for hint in VIRTUAL_HINTS):
            continue
        if any(hint in low for hint in _OTHER_VIRTUAL_HINTS):
            continue
        if flags & _DISPLAY_DEVICE_ATTACHED:
            return name
        if not inactive:
            inactive = name
    return inactive


def is_display_attached(device: str) -> bool:
    if not device:
        return False
    return any(d.device.lower() == device.lower() for d in list_displays())


def _query_paths(flag: int) -> tuple[list[_PATH_INFO], list[_MODE_INFO]]:
    if os.name != "nt":
        return [], []
    user32 = ctypes.windll.user32
    n_paths = wintypes.UINT()
    n_modes = wintypes.UINT()
    err = user32.GetDisplayConfigBufferSizes(flag, ctypes.byref(n_paths), ctypes.byref(n_modes))
    if err:
        log.warning("GetDisplayConfigBufferSizes failed: %d", err)
        return [], []
    paths = (_PATH_INFO * max(1, n_paths.value))()
    modes = (_MODE_INFO * max(1, n_modes.value))()
    err = user32.QueryDisplayConfig(flag, ctypes.byref(n_paths), paths, ctypes.byref(n_modes), modes, None)
    if err:
        log.warning("QueryDisplayConfig failed: %d", err)
        return [], []
    return list(paths[: n_paths.value]), list(modes[: n_modes.value])


def _path_source_name(path) -> str:
    r"""GDI name of a path's source (e.g. ``\\.\DISPLAY24``).

    The target-side lookup needs the monitor's EDID and a virtual head has
    none (it answers ERROR_INVALID_PARAMETER), but the source name works for
    inactive paths too - which is how the head is found once it is gone from
    the desktop.
    """
    if os.name != "nt":
        return ""
    user32 = ctypes.windll.user32
    info = _SOURCE_DEVICE_NAME()
    info.headerSize = ctypes.sizeof(_SOURCE_DEVICE_NAME)
    info.headerType = _DEVICE_INFO_GET_SOURCE_NAME
    info.headerAdapterLuid = path.sourceInfo.adapterLuid
    info.headerId = path.sourceInfo.id
    if user32.DisplayConfigGetDeviceInfo(ctypes.byref(info)) != 0:
        return ""
    return info.outputDeviceName


def _set_display_config(paths: list[_PATH_INFO], modes: list[_MODE_INFO], save: bool) -> int:
    user32 = ctypes.windll.user32
    arr_p = (_PATH_INFO * len(paths))(*paths)
    arr_m = (_MODE_INFO * len(modes))(*modes)
    flags = _SDC_APPLY | _SDC_USE_SUPPLIED_DISPLAY_CONFIG | _SDC_ALLOW_CHANGES
    if save:
        flags |= _SDC_SAVE_TO_DATABASE
    return user32.SetDisplayConfig(len(paths), arr_p, len(modes), arr_m, flags)


def move_windows_off(bounds: tuple[int, int, int, int]) -> int:
    """Park every ordinary window on the primary display before a head dies.

    Windows minimizes whatever it finds on a display that disappears, and
    restoring such a window can put it back where nobody can reach it - the
    Telegram-was-somewhere-unreachable report.  Moving the windows first, in
    the short moment the head still exists, is deterministic: they end up
    centred on the primary and survive the removal untouched.  Minimized
    windows are left alone (they have no position to lose and Windows
    restores them onto a real display), as are this process's own windows
    and the shell's.
    """
    if os.name != "nt":
        return 0
    user32 = ctypes.windll.user32
    primary = next((d for d in list_displays() if d.primary), None)
    if primary is None:
        return 0
    left, top, right, bottom = bounds
    my_pid = os.getpid()
    skip_classes = {
        "Shell_TrayWnd",
        "Shell_SecondaryTrayWnd",
        "Progman",
        "WorkerW",
        "NotifyIconOverflowWindow",
    }
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.IsZoomed.argtypes = [wintypes.HWND]
    user32.IsZoomed.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    moved = 0

    def _on_window(hwnd, _lparam):
        nonlocal moved
        try:
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == my_pid:
                return True
            class_name = ctypes.create_unicode_buffer(64)
            if user32.GetClassNameW(hwnd, class_name, 64) and class_name.value in skip_classes:
                return True
            rect = wintypes.RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return True
            if rect.right <= left or rect.left >= right or rect.bottom <= top or rect.top >= bottom:
                return True  # lives on another display
            x = primary.bounds[0] + max(0, (primary.width - (rect.right - rect.left)) // 2)
            y = primary.bounds[1] + max(0, (primary.height - (rect.bottom - rect.top)) // 2)
            maximized = bool(user32.IsZoomed(hwnd))
            if maximized:
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE, so the move is legal
            user32.SetWindowPos(hwnd, None, x, y, 0, 0, 0x0001 | 0x0004 | 0x0010)
            if maximized:
                user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
            moved += 1
        except Exception:  # pragma: no cover - one odd window must not stop the sweep
            log.debug("could not move a window off %s", bounds, exc_info=True)
        return True

    callback = callback_type(_on_window)
    user32.EnumWindows(callback, 0)
    return moved


def attach_virtual_display(device: str, width: int = 1280, height: int = 720) -> bool:
    """Bring an idle virtual head into the desktop, to the right of the primary.

    The head is given its own path plus modes (source at 1280x720, target
    signal 720p60); the two physical paths are copied over verbatim.  The
    attach is deliberately *not* saved to the display database: the head only
    has to exist while the mirror runs, and a session-only topology means a
    crash or a reboot cannot leave it behind in Display Settings - the next
    daemon start would remove any leftover anyway.
    """
    if os.name != "nt" or not device:
        return False
    if is_display_attached(device):
        return True
    paths, modes = _query_paths(_QDC_ALL_PATHS)
    if not paths:
        return False
    head = None
    for path in paths:
        if _path_source_name(path).lower() == device.lower():
            head = path
            break
    if head is None:
        log.warning("virtual display %s has no display path", device)
        return False

    kept: list[_PATH_INFO] = []
    out_modes: list[_MODE_INFO] = []

    def _add_mode(entry: _MODE_INFO) -> int:
        out_modes.append(entry)
        return len(out_modes) - 1

    for path in paths:
        if path is head or not (path.flags & _PATH_ACTIVE):
            continue
        source_index = path.sourceInfo.modeInfoIdx
        target_index = path.targetInfo.modeInfoIdx
        if source_index != _INVALID_INDEX:
            path.sourceInfo.modeInfoIdx = _add_mode(modes[source_index])
        if target_index != _INVALID_INDEX:
            path.targetInfo.modeInfoIdx = _add_mode(modes[target_index])
        path.flags |= _PATH_ACTIVE
        kept.append(path)
    if not kept:
        # Nothing else is on the desktop: applying this would blank every
        # real display instead of extending it.
        log.warning("virtual display attach: no active paths to keep")
        return False

    primary = next((d for d in list_displays() if d.primary), None)
    x = primary.bounds[2] if primary else width
    y = primary.bounds[1] if primary else 0

    source = _MODE_INFO()
    source.infoType = _MODE_SOURCE
    source.id = head.sourceInfo.id
    source.adapterLuid = head.sourceInfo.adapterLuid
    fields = (ctypes.c_int32 * 5)(width, height, 0, x, y)
    ctypes.memmove(ctypes.byref(source.u), ctypes.byref(fields), ctypes.sizeof(fields))
    head.sourceInfo.modeInfoIdx = _add_mode(source)

    target = _MODE_INFO()
    target.infoType = _MODE_TARGET
    target.id = head.targetInfo.id
    target.adapterLuid = head.targetInfo.adapterLuid
    signal = _VIDEO_SIGNAL_INFO()
    signal.pixelRate = 74_250_000  # CTA-861 720p60: 1650x750 total at 60 Hz
    signal.hSyncFreq.Numerator = 45_000
    signal.hSyncFreq.Denominator = 1
    signal.vSyncFreq.Numerator = 60
    signal.vSyncFreq.Denominator = 1
    signal.activeSize.cx = width
    signal.activeSize.cy = height
    signal.totalSize.cx = 1650
    signal.totalSize.cy = 750
    signal.scaling = 1  # DISPLAYCONFIG_SCALING_IDENTITY
    ctypes.memmove(ctypes.byref(target.u), ctypes.byref(signal), ctypes.sizeof(signal))
    head.targetInfo.modeInfoIdx = _add_mode(target)

    head.flags = _PATH_ACTIVE
    kept.insert(0, head)
    err = _set_display_config(kept, out_modes, save=False)
    if err:
        log.warning("could not attach virtual display %s: %d", device, err)
        return False
    log.info("virtual display %s attached at (%d, %d)", device, x, y)
    return True


def detach_virtual_display(device: str) -> bool:
    """Move windows off ``device`` and take it out of the desktop.

    Saving the shortened topology (unlike the attach, which is session-only)
    is what keeps the head out of Display Settings across reboots.  Returns
    ``True`` when the desktop no longer has the head, including the already
    gone case.
    """
    if os.name != "nt" or not device:
        return False
    display = next((d for d in list_displays() if d.device.lower() == device.lower()), None)
    if display is None:
        return True
    moved = move_windows_off(display.bounds)
    if moved:
        log.info("moved %d window(s) off %s before removal", moved, device)

    paths, modes = _query_paths(_QDC_ONLY_ACTIVE_PATHS)
    drop = None
    for index, path in enumerate(paths):
        if _path_source_name(path).lower() == device.lower():
            drop = index
            break
    if drop is None:
        return True  # already out of the active topology

    mode_map: dict[int, int] = {}
    kept_modes: list[_MODE_INFO] = []

    def _keep(index: int) -> int:
        if index == _INVALID_INDEX:
            return index
        if index not in mode_map:
            mode_map[index] = len(kept_modes)
            kept_modes.append(modes[index])
        return mode_map[index]

    kept_paths: list[_PATH_INFO] = []
    for index, path in enumerate(paths):
        if index == drop:
            continue
        path.sourceInfo.modeInfoIdx = _keep(path.sourceInfo.modeInfoIdx)
        path.targetInfo.modeInfoIdx = _keep(path.targetInfo.modeInfoIdx)
        kept_paths.append(path)
    if not kept_paths:
        log.warning("virtual display detach: refusing to leave the desktop empty")
        return False
    err = _set_display_config(kept_paths, kept_modes, save=True)
    if err:
        log.warning("could not remove virtual display %s: %d", device, err)
        return False
    log.info("virtual display %s removed from the desktop", device)
    return True

