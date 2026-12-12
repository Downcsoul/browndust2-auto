"""Save one client-area screenshot of the Brown Dust II window for inspection."""
import ctypes
import os
import sys
import tempfile

from PIL import ImageGrab

user32 = ctypes.windll.user32
TITLE = "BrownDust II"


def find_window():
    hwnd = user32.FindWindowW(None, TITLE)
    if hwnd:
        return hwnd
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def _cb(h, _l):
        n = user32.GetWindowTextLengthW(h)
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(h, buf, n + 1)
            if TITLE in buf.value and user32.IsWindowVisible(h):
                found.append(h)
        return True

    user32.EnumWindows(_cb, None)
    return found[0] if found else 0


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    hwnd = find_window()
    if not hwnd:
        print("window_not_found")
        return 1

    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                    ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    rc = RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rc))
    tl = POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(tl))
    img = ImageGrab.grab(
        bbox=(tl.x, tl.y, tl.x + rc.right, tl.y + rc.bottom), all_screens=True
    )
    img = img.resize((img.width // 2, img.height // 2))
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        tempfile.gettempdir(), "bd2_shot.png"
    )
    img.save(out)
    print({"saved": out, "size": list(img.size), "foreground": user32.GetForegroundWindow() == hwnd})
    return 0


if __name__ == "__main__":
    sys.exit(main())
