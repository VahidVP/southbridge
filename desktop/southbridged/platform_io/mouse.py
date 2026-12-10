from __future__ import annotations

import ctypes
import logging
import os

log = logging.getLogger("southbridge.platform.mouse")

_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_MIDDLEDOWN = 0x0020
_MOUSEEVENTF_MIDDLEUP = 0x0040
_MOUSEEVENTF_WHEEL = 0x0800

if os.name == "nt":
    from ctypes import wintypes

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", _MOUSEINPUT),
            ("ki", _KEYBDINPUT),
            ("hi", _HARDWAREINPUT),
        ]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]

    _USER32 = ctypes.WinDLL("user32")
    _SEND_INPUT = ctypes.WINFUNCTYPE(
        wintypes.UINT,
        wintypes.UINT,
        ctypes.POINTER(_INPUT),
        ctypes.c_int,
    )(("SendInput", _USER32))
    _INPUT_SIZE = ctypes.sizeof(_INPUT)


def _win_send_mouse(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> None:
    inp = _INPUT(type=0)
    inp.union.mi = _MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
    _SEND_INPUT(1, ctypes.byref(inp), _INPUT_SIZE)


def move_to(x: int, y: int) -> bool:
    """Place the cursor at absolute desktop coordinates (may be negative)."""
    if os.name != "nt":
        return False
    return bool(ctypes.windll.user32.SetCursorPos(int(x), int(y)))


def press(button: int = 0, down: bool = True) -> None:
    """Press or release a mouse button: 0 left, 1 right, 2 middle."""
    if os.name != "nt":
        return
    pair = {
        0: (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP),
        1: (_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP),
        2: (_MOUSEEVENTF_MIDDLEDOWN, _MOUSEEVENTF_MIDDLEUP),
    }.get(button, (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP))
    _win_send_mouse(pair[0] if down else pair[1])


def scroll(amount: float) -> None:
    """Turn the wheel: positive scrolls away from the user, in Windows ticks."""
    if os.name != "nt" or not amount:
        return
    _win_send_mouse(_MOUSEEVENTF_WHEEL, data=int(round(amount * 120)))


class RelativeMouse:
    def __init__(self) -> None:
        self._backend = None
        self._kind = "null"
        self._acc_x: float = 0.0
        self._acc_y: float = 0.0
        self._scroll_acc: float = 0.0

    def open(self) -> None:
        if os.name == "nt":
            self._backend = _WinSendInput()
            self._kind = "win32"
        elif os.path.exists("/dev/uinput"):
            self._backend = _UInputMouse()
            self._kind = "uinput"
        else:
            self._backend = _NullMouse()
            self._kind = "null"
        self._backend.open()
        log.info("mouse backend: %s", self._kind)

    def close(self) -> None:
        if self._backend:
            self._backend.close()

    def move(self, dx: float, dy: float) -> None:
        if not self._backend:
            return
        self._acc_x += dx
        self._acc_y += dy
        step_x = int(self._acc_x)
        step_y = int(self._acc_y)
        if step_x != 0 or step_y != 0:
            self._acc_x -= step_x
            self._acc_y -= step_y
            self._backend.move(step_x, step_y)

    def click(self, button: int = 0) -> None:
        if self._backend:
            self._backend.click(button)

    def scroll(self, amount: float) -> None:
        if not self._backend:
            return
        self._scroll_acc += amount
        ticks = int(self._scroll_acc)
        if ticks:
            self._scroll_acc -= ticks
            self._backend.scroll(ticks)


class _NullMouse:
    def open(self) -> None:
        pass

    def close(self) -> None:
        pass

    def move(self, dx: float, dy: float) -> None:
        pass

    def click(self, button: int) -> None:
        pass

    def scroll(self, amount: float) -> None:
        pass


class _WinSendInput:
    def open(self) -> None:
        pass

    def close(self) -> None:
        pass

    def move(self, dx: float, dy: float) -> None:
        _win_send_mouse(_MOUSEEVENTF_MOVE, dx=int(dx), dy=int(dy))

    def click(self, button: int) -> None:
        press(button, True)
        press(button, False)

    def scroll(self, amount: float) -> None:
        if amount:
            _win_send_mouse(_MOUSEEVENTF_WHEEL, data=int(round(amount * 120)))


class _UInputMouse:
    BUS_VIRTUAL = 0x06
    BTN_LEFT = 0x110
    REL_X = 0x00
    REL_Y = 0x01
    REL_WHEEL = 0x08
    UI_SET_EVBIT = 0x40045564
    UI_SET_KEYBIT = 0x40045565
    UI_SET_RELBIT = 0x40045566
    UI_DEV_CREATE = 0x5501
    UI_DEV_DESTROY = 0x5502

    def open(self) -> None:
        import fcntl
        import struct

        self._fcntl = fcntl
        self._struct = struct
        fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        self._fd = fd
        fcntl.ioctl(fd, self.UI_SET_EVBIT, 0x01)
        fcntl.ioctl(fd, self.UI_SET_EVBIT, 0x02)
        fcntl.ioctl(fd, self.UI_SET_KEYBIT, self.BTN_LEFT)
        fcntl.ioctl(fd, self.UI_SET_KEYBIT, self.BTN_LEFT + 1)
        fcntl.ioctl(fd, self.UI_SET_RELBIT, self.REL_X)
        fcntl.ioctl(fd, self.UI_SET_RELBIT, self.REL_Y)
        fcntl.ioctl(fd, self.UI_SET_RELBIT, self.REL_WHEEL)

        name = b"southbridge virtual mouse".ljust(80, b"\x00")
        fmt = "80sHHHHI" + "i" * (64 * 4)
        zeros = [0] * (64 * 4)
        blob = struct.pack(fmt, name, self.BUS_VIRTUAL, 0x1234, 0x5678, 1, 0, *zeros)
        os.write(fd, blob)
        fcntl.ioctl(fd, self.UI_DEV_CREATE, 0)

    def close(self) -> None:
        if getattr(self, "_fd", None) is not None:
            import contextlib

            with contextlib.suppress(OSError):
                self._fcntl.ioctl(self._fd, self.UI_DEV_DESTROY, 0)
            os.close(self._fd)
            self._fd = None

    def _emit(self, etype: int, code: int, value: int) -> None:
        os.write(self._fd, self._struct.pack("<HHi", etype, code, value))

    def move(self, dx: float, dy: float) -> None:
        self._emit(0x02, self.REL_X, int(round(dx)))
        self._emit(0x02, self.REL_Y, int(round(dy)))
        self._emit(0x00, 0, 0)

    def click(self, button: int) -> None:
        code = self.BTN_LEFT + button
        self._emit(0x01, code, 1)
        self._emit(0x00, 0, 0)
        self._emit(0x01, code, 0)
        self._emit(0x00, 0, 0)

    def scroll(self, amount: float) -> None:
        if amount:
            self._emit(0x02, self.REL_WHEEL, int(round(amount)))
            self._emit(0x00, 0, 0)
