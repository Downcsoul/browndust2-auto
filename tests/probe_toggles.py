"""Measure the Mirror Wars auto-battle toggle switches from the live client.

OCR cannot read a switch state, so sample the switch block's mean colour and
saturation. The 后台模式 row is always OFF and is used as the OFF reference.
"""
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
    w, h = rc.right, rc.bottom
    img = ImageGrab.grab(bbox=(tl.x, tl.y, tl.x + w, tl.y + h), all_screens=True)
    print({"client": [w, h]})

    rows = {
        "free_cocktail": 379,
        "auto_skip": 567,
        "background_ref": 685,
    }
    x0, x1 = int(w * 0.666), int(w * 0.694)
    for name, cy in rows.items():
        box = img.crop((x0, cy - 12, x1, cy + 12)).convert("RGB")
        px = list(box.getdata())
        n = len(px)
        mr = sum(p[0] for p in px) / n
        mg = sum(p[1] for p in px) / n
        mb = sum(p[2] for p in px) / n
        mx, mn = max(mr, mg, mb), min(mr, mg, mb)
        sat = 0.0 if mx == 0 else (mx - mn) / mx
        print({"row": name, "mean": [round(mr), round(mg), round(mb)],
               "sat": round(sat, 3)})
    img.save(os.path.join(tempfile.gettempdir(), "bd2_toggles.png"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
