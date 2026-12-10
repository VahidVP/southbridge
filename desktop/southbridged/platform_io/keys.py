from __future__ import annotations

import logging
import os

log = logging.getLogger("southbridge.platform.keys")

VK = {
    "ctrl": 0x11,
    "shift": 0x10,
    "alt": 0x12,
    "esc": 0x1B,
    "tab": 0x09,
    "c": 0x43,
    "v": 0x56,
}

VK_BACK = 0x08
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004


def _utf16_units(text: str) -> list[int]:
    raw = text.encode("utf-16-le")
    return [int.from_bytes(raw[i : i + 2], "little") for i in range(0, len(raw), 2)]


def diff_typed(old: str, new: str) -> tuple[int, list[int]]:
    """How to move the PC's text from *old* to *new*: (backspaces, units to type).

    The phone sends the whole field; the PC applies only the difference, so a
    mid-string edit does not retype everything.  Counting in UTF-16 units keeps
    surrogate pairs (emoji) deletable one unit at a time, exactly like WM_CHAR
    consumers see them.
    """
    a, b = _utf16_units(old), _utf16_units(new)
    i = 0
    while i < len(a) and i < len(b) and a[i] == b[i]:
        i += 1
    j = 0
    while j < len(a) - i and j < len(b) - i and a[len(a) - 1 - j] == b[len(b) - 1 - j]:
        j += 1
    return len(a) - i - j, b[i : len(b) - j]


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("ki", _KEYBDINPUT),
            ("pad", ctypes.c_ubyte * 32),  # MOUSEINPUT is the widest union member
        ]

    class _INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]

    _USER32 = ctypes.WinDLL("user32")
    _SEND_INPUT = ctypes.WINFUNCTYPE(
        wintypes.UINT,
        wintypes.UINT,
        ctypes.POINTER(_INPUT),
        ctypes.c_int,
    )(("SendInput", _USER32))
    _INPUT_SIZE = ctypes.sizeof(_INPUT)


def type_unicode(backspaces: int, units: list[int]) -> None:
    """Type backspaces and UTF-16 units through SendInput (layout-independent)."""
    if os.name != "nt":
        log.info("keystroke stub: backspaces=%d units=%d", backspaces, len(units))
        return
    events: list[_INPUT] = []
    for _ in range(backspaces):
        for flags in (0, KEYEVENTF_KEYUP):
            events.append(_INPUT(type=INPUT_KEYBOARD, ki=_KEYBDINPUT(wVk=VK_BACK, dwFlags=flags)))
    for unit in units:
        for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
            events.append(_INPUT(type=INPUT_KEYBOARD, ki=_KEYBDINPUT(wScan=unit, dwFlags=flags)))
    if not events:
        return
    buf = (_INPUT * len(events))(*events)
    sent = _SEND_INPUT(len(events), buf, _INPUT_SIZE)
    if sent != len(events):
        log.warning("SendInput sent %d/%d events", sent, len(events))


class KeyInjector:
    def open(self) -> None:
        self._kind = "win32" if os.name == "nt" else "stub"
        log.info("key injector: %s", self._kind)

    def close(self) -> None:
        pass

    def hotkey(self, keys: list[str]) -> None:
        if os.name == "nt":
            import ctypes

            for key in keys[:-1]:
                vk = VK.get(key.lower())
                if vk:
                    ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
            last = VK.get(keys[-1].lower())
            if last:
                ctypes.windll.user32.keybd_event(last, 0, 0, 0)
                ctypes.windll.user32.keybd_event(last, 0, 2, 0)
            for key in reversed(keys[:-1]):
                vk = VK.get(key.lower())
                if vk:
                    ctypes.windll.user32.keybd_event(vk, 0, 2, 0)
        else:
            log.info("key hotkey (stub linux): %s", "+".join(keys))
