from __future__ import annotations

import ctypes
import io
import logging
import struct
from ctypes import wintypes

log = logging.getLogger("southbridge.platform.clipboard")

CF_DIB = 8
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
PNG_FORMAT_NAME = "PNG"
MAX_IMAGE_BYTES = 6 * 1024 * 1024
JPEG_QUALITY = 90

_bound = False
_png_format = 0


def _bind() -> None:
    global _bound, _png_format
    if _bound:
        return
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT
    user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalSize.argtypes = [wintypes.HANDLE]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalFree.argtypes = [wintypes.HANDLE]
    kernel32.GlobalFree.restype = wintypes.HANDLE
    _png_format = user32.RegisterClipboardFormatW(PNG_FORMAT_NAME)
    _bound = True


def sequence_number() -> int:
    """Cheap change counter: bumps whenever the clipboard content changes."""
    _bind()
    return int(ctypes.windll.user32.GetClipboardSequenceNumber())


def _open() -> bool:
    _bind()
    return bool(ctypes.windll.user32.OpenClipboard(None))


def _close() -> None:
    ctypes.windll.user32.CloseClipboard()


def _read_format(fmt: int) -> bytes | None:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if not user32.IsClipboardFormatAvailable(fmt):
        return None
    handle = user32.GetClipboardData(fmt)
    if not handle:
        return None
    size = int(kernel32.GlobalSize(handle))
    if size <= 0:
        return None
    ptr = kernel32.GlobalLock(handle)
    if not ptr:
        return None
    try:
        return ctypes.string_at(ptr, size)
    finally:
        kernel32.GlobalUnlock(handle)


def read_text() -> str | None:
    """Current CF_UNICODETEXT payload, or ``None`` when it is not text."""
    if not _open():
        return None
    try:
        raw = _read_format(CF_UNICODETEXT)
    finally:
        _close()
    if not raw:
        return None
    return raw.decode("utf-16-le", "replace").rstrip("\x00")


def _dib_to_image(raw: bytes):
    """Decode a CF_DIB (BITMAPINFOHEADER + bottom-up pixels) into a PIL image."""
    from PIL import Image

    if len(raw) < 40:
        return None
    bi_size, width, height, planes, bit_count, compression = struct.unpack_from("<IiiHHI", raw, 0)
    if width <= 0 or height == 0 or planes != 1:
        return None
    if bit_count not in (24, 32):
        return None
    if compression not in (0, 3):  # BI_RGB or BI_BITFIELDS
        return None
    top_down = height < 0
    rows = abs(height)
    offset = bi_size
    if compression == 3:
        if len(raw) < bi_size + 12:
            return None
        masks = struct.unpack_from("<III", raw, bi_size)
        # Anything but the usual 0x00RRGGBB layout needs channel swizzling.
        if masks != (0x00FF0000, 0x0000FF00, 0x000000FF):
            return None
        offset = bi_size + 12
    raw_mode = "BGRA" if bit_count == 32 else "BGR"
    stride = (width * bit_count + 31) // 32 * 4
    need = offset + stride * rows
    if len(raw) < need:
        return None
    body = raw[offset:need]
    # A bottom-up DIB starts at the last scanline; PIL flips it back with -1.
    orientation = 1 if top_down else -1
    try:
        return Image.frombytes("RGB", (width, rows), body, "raw", raw_mode, stride, orientation)
    except Exception as exc:
        log.debug("DIB decode failed: %s", exc)
        return None


def encode_image(image) -> bytes:
    """PNG while it stays small, JPEG for photographs."""
    if image.mode not in ("RGB", "L"):
        rgba = image.convert("RGBA")
        buffer = io.BytesIO()
        rgba.save(buffer, format="PNG", optimize=True)
        if buffer.tell() <= MAX_IMAGE_BYTES:
            return buffer.getvalue()
        image = rgba.convert("RGB")
    elif image.mode == "L":
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", optimize=True)
        if buffer.tell() <= MAX_IMAGE_BYTES:
            return buffer.getvalue()
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return buffer.getvalue()


def read_clipboard() -> tuple[str | None, bytes | None] | None:
    """Snapshot of the clipboard as ``(text, image_bytes)``.

    ``None`` means the clipboard could not be opened right now (some other
    application owns it), which the caller retries instead of treating as an
    empty clipboard.
    """
    if not _open():
        return None
    try:
        raw_text = _read_format(CF_UNICODETEXT)
        text = raw_text.decode("utf-16-le", "replace").rstrip("\x00") if raw_text else None
        image = None
        if not text:
            if _png_format:
                png = _read_format(_png_format)
                if png and len(png) <= MAX_IMAGE_BYTES:
                    image = png
            if image is None:
                dib = _read_format(CF_DIB)
                if dib:
                    decoded = _dib_to_image(dib)
                    if decoded is not None:
                        image = encode_image(decoded)
    finally:
        _close()
    if text:
        return text, None
    return None, image


def _alloc_blob(data: bytes):
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not handle:
        return None
    ptr = kernel32.GlobalLock(handle)
    if not ptr:
        kernel32.GlobalFree(handle)
        return None
    try:
        ctypes.memmove(ptr, data, len(data))
    finally:
        kernel32.GlobalUnlock(handle)
    return handle


def _set_format(fmt: int, data: bytes) -> bool:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    handle = _alloc_blob(data)
    if not handle:
        return False
    if not user32.SetClipboardData(fmt, handle):
        kernel32.GlobalFree(handle)
        return False
    return True


def write_text(text: str) -> bool:
    """Replace the clipboard with a single text payload."""
    if not _open():
        return False
    try:
        user32 = ctypes.windll.user32
        if not user32.EmptyClipboard():
            return False
        return _set_format(CF_UNICODETEXT, text.encode("utf-16-le") + b"\x00\x00")
    finally:
        _close()


def _image_to_dib(image) -> bytes:
    """RGB PIL image → BITMAPINFOHEADER + bottom-up 24bpp scanlines."""
    rgb = image.convert("RGB")
    width, height = rgb.size
    stride = (width * 3 + 3) & ~3
    blob = bytearray(40 + stride * height)
    struct.pack_into(
        "<IiiHHIIiiII",
        blob,
        0,
        40,
        width,
        height,
        1,
        24,
        0,
        0,
        2835,
        2835,
        0,
        0,
    )
    pixels = rgb.tobytes()
    for y in range(height):
        src = (height - 1 - y) * width * 3
        dst = 40 + y * stride
        blob[dst : dst + width * 3] = pixels[src : src + width * 3]
    return bytes(blob)


def write_image(data: bytes) -> bool:
    """Put image bytes (PNG/JPEG/anything PIL can open) on the clipboard."""
    from PIL import Image

    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception as exc:
        log.warning("clipboard image rejected: %s", exc)
        return False
    dib = _image_to_dib(image)
    png: bytes | None = None
    if image.mode in ("RGBA", "LA", "P") or (image.mode == "RGB" and len(data) <= MAX_IMAGE_BYTES):
        buffer = io.BytesIO()
        try:
            image.save(buffer, format="PNG", optimize=True)
            png = buffer.getvalue()
        except Exception:
            png = None
    if not _open():
        return False
    try:
        user32 = ctypes.windll.user32
        if not user32.EmptyClipboard():
            return False
        ok = _set_format(CF_DIB, dib)
        if ok and png and len(png) <= MAX_IMAGE_BYTES and _png_format:
            _set_format(_png_format, png)
        return ok
    finally:
        _close()
