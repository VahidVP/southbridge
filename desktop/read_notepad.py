import ctypes
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

user32 = ctypes.windll.user32
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E

ENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_int, ctypes.c_int)


def find(class_name=None, title=None):
    return user32.FindWindowW(class_name, title)


def child_edit(hwnd):
    found = []

    def cb(ch, _):
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(ch, buf, 256)
        name = buf.value
        if name == "Edit" or "EDIT" in name:
            found.append(ch)
        return True

    user32.EnumChildWindows(hwnd, ENUMPROC(cb), None)
    return found[0] if found else None


def read_edit(edit):
    length = user32.SendMessageW(edit, WM_GETTEXTLENGTH, 0, 0)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.SendMessageW(edit, WM_GETTEXT, length + 1, buf)
    return buf.value


def main():
    hwnd = find(title="SouthbridgeTypeTarget") or find(class_name="Notepad")
    if not hwnd:
        print("TARGET_NOT_FOUND")
        sys.exit(1)
    edit = child_edit(hwnd)
    if not edit:
        print("EDIT_NOT_FOUND")
        sys.exit(1)
    print("TARGET_TEXT=" + repr(read_edit(edit)))


if __name__ == "__main__":
    main()
