"""Save a cropped, full-resolution region of the client for inspection."""
import ctypes
import sys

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
    w, h = rc.right, rc.bottom
    img = ImageGrab.grab(bbox=(tl.x, tl.y, tl.x + w, tl.y + h), all_screens=True)

    # argv: out_path x0 y0 x1 y1  (client-relative fractions 0..1)
    out = sys.argv[1]
    fx0, fy0, fx1, fy1 = (float(v) for v in sys.argv[2:6])
    box = (int(w * fx0), int(h * fy0), int(w * fx1), int(h * fy1))
    crop = img.crop(box)
    crop.save(out)
    print({"saved": out, "box": box, "size": list(crop.size)})
    return 0


if __name__ == "__main__":
    sys.exit(main())
