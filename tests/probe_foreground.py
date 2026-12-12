"""Bring the Brown Dust II window to the foreground.

Reliable recipe on this machine: SetForegroundWindow alone returns 0, so
attach to the foreground window's thread, raise the target, wrap the call in a
synthetic ALT press/release, then detach.
"""
import ctypes
import sys
import time

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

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


def foreground(hwnd):
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        time.sleep(0.6)
    fg = user32.GetForegroundWindow()
    tid_fg = user32.GetWindowThreadProcessId(fg, None)
    tid_me = kernel32.GetCurrentThreadId()
    attached = False
    if tid_fg and tid_fg != tid_me:
        attached = bool(user32.AttachThreadInput(tid_me, tid_fg, True))
    try:
        user32.BringWindowToTop(hwnd)
        # ALT down/up around the call defeats the foreground lock.
        VK_MENU, KEYEVENTF_KEYUP = 0x12, 0x0002
        user32.keybd_event(VK_MENU, 0, 0, 0)
        ok = bool(user32.SetForegroundWindow(hwnd))
        user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.4)
        return ok, attached, user32.GetForegroundWindow() == hwnd
    finally:
        if attached:
            user32.AttachThreadInput(tid_me, tid_fg, False)


if __name__ == "__main__":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    h = find_window()
    if not h:
        print("window_not_found")
        sys.exit(1)
    ok, attached, is_fg = foreground(h)
    print({"hwnd": h, "set_ok": ok, "attached": attached, "is_foreground": is_fg})
