"""Print refresh rate + bounds for every connected display (incl. the VDD head)."""

import ctypes
from ctypes import Structure, c_long, c_uint, c_ulong, c_ushort, c_wchar, sizeof


class DEVMODE(Structure):
    _fields_ = [
        ("dmDeviceName", c_wchar * 32),
        ("dmSpecVersion", c_ushort),
        ("dmDriverVersion", c_ushort),
        ("dmSize", c_ushort),
        ("dmDriverExtra", c_ushort),
        ("dmFields", c_uint),
        ("dmPositionX", c_long),
        ("dmPositionY", c_long),
        ("dmDisplayOrientation", c_ulong),
        ("dmDisplayFixedOutput", c_ulong),
        ("dmColor", c_ushort),
        ("dmDuplex", c_ushort),
        ("dmYResolution", c_ushort),
        ("dmTTOption", c_ushort),
        ("dmCollate", c_ushort),
        ("dmFormName", c_wchar * 32),
        ("dmLogPixels", c_ushort),
        ("dmBitsPerPel", c_ulong),
        ("dmPelsWidth", c_ulong),
        ("dmPelsHeight", c_ulong),
        ("dmDisplayFlags", c_ulong),
        ("dmDisplayFrequency", c_ulong),
        ("dmICMMethod", c_ulong),
        ("dmICMIntent", c_ulong),
        ("dmMediaType", c_ulong),
        ("dmDitherType", c_ulong),
        ("dmReserved1", c_ulong),
        ("dmReserved2", c_ulong),
        ("dmPanningWidth", c_ulong),
        ("dmPanningHeight", c_ulong),
    ]


def main() -> None:
    user32 = ctypes.windll.user32
    for dev in (r"\\.\DISPLAY1", r"\\.\DISPLAY2", r"\\.\DISPLAY41"):
        dm = DEVMODE()
        dm.dmSize = sizeof(DEVMODE)
        ok = user32.EnumDisplaySettingsW(dev, 0xFFFFFFFF, ctypes.byref(dm))
        print(
            f"{dev}: ok={ok} {dm.dmPelsWidth}x{dm.dmPelsHeight} "
            f"@{dm.dmDisplayFrequency}Hz bpp={dm.dmBitsPerPel} pos=({dm.dmPositionX},{dm.dmPositionY})"
        )


if __name__ == "__main__":
    main()
