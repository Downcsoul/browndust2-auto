"""Low-level Windows SendInput mouse and hardware scan-code keyboard backend.

Replaces ``pyautogui`` for all game input so clicks, drags, scrolls and key
presses avoid ``pyautogui.PAUSE`` overhead, use consistent 20 ms frame-safe
dwells (preventing 60 fps Unity clients from dropping 0 ms events), and send
real hardware scan codes for movement / control keys.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import time
from typing import Callable

# Win32 SendInput constants
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
WHEEL_DELTA = 120

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

KEY_ALIASES = {
    "escape": "esc",
    "return": "enter",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
}

# Hardware scan codes (Set 1) + extended flag for all allowlisted game keys.
KEY_SCANCODES: dict[str, tuple[int, bool]] = {
    "esc": (0x01, False),
    "1": (0x02, False),
    "2": (0x03, False),
    "3": (0x04, False),
    "4": (0x05, False),
    "5": (0x06, False),
    "6": (0x07, False),
    "7": (0x08, False),
    "8": (0x09, False),
    "9": (0x0A, False),
    "backspace": (0x0E, False),
    "tab": (0x0F, False),
    "q": (0x10, False),
    "w": (0x11, False),
    "p": (0x19, False),
    "enter": (0x1C, False),
    "a": (0x1E, False),
    "s": (0x1F, False),
    "d": (0x20, False),
    "f": (0x21, False),
    "space": (0x39, False),
    "up": (0x48, True),
    "left": (0x4B, True),
    "right": (0x4D, True),
    "down": (0x50, True),
}


class _MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KeybdInput(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HardwareInput(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _InputUnion(ctypes.Union):
    _fields_ = [
        ("mi", _MouseInput),
        ("ki", _KeybdInput),
        ("hi", _HardwareInput),
    ]


class _Input(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("u", _InputUnion),
    ]


_USER32 = None


def _user32():
    global _USER32
    if _USER32 is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int]
        u.SendInput.restype = wintypes.UINT
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.GetSystemMetrics.restype = ctypes.c_int
        _USER32 = u
    return _USER32


def _send(event: _Input, label: str = "input") -> None:
    u = _user32()
    ctypes.set_last_error(0)
    if u.SendInput(1, ctypes.byref(event), ctypes.sizeof(_Input)) != 1:
        raise RuntimeError(
            f"SendInput failed for {label} (winerror={ctypes.get_last_error()})."
        )


def virtual_screen_bounds() -> tuple[int, int, int, int]:
    """Return ``(left, top, width, height)`` of the Windows virtual desktop."""
    u = _user32()
    v_left = int(u.GetSystemMetrics(SM_XVIRTUALSCREEN))
    v_top = int(u.GetSystemMetrics(SM_YVIRTUALSCREEN))
    v_w = int(u.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    v_h = int(u.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    if v_w <= 0 or v_h <= 0:
        v_left, v_top = 0, 0
        v_w = max(1, int(u.GetSystemMetrics(0)))
        v_h = max(1, int(u.GetSystemMetrics(1)))
    return v_left, v_top, v_w, v_h


def to_absolute_coords(
    x: float,
    y: float,
    bounds: tuple[int, int, int, int] | None = None,
) -> tuple[int, int]:
    """Map physical desktop pixels into SendInput [0..65535] virtual desktop space."""
    v_left, v_top, v_w, v_h = bounds if bounds is not None else virtual_screen_bounds()
    nx = int(round((float(x) - v_left) * 65535.0 / max(1, v_w - 1)))
    ny = int(round((float(y) - v_top) * 65535.0 / max(1, v_h - 1)))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def move(x: float, y: float) -> None:
    """Move the cursor to physical desktop pixel ``(x, y)`` via SendInput."""
    nx, ny = to_absolute_coords(x, y)
    flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    _send(_Input(type=INPUT_MOUSE, mi=_MouseInput(nx, ny, 0, flags, 0, 0)), "mouse_move")


def click(
    x: float,
    y: float,
    *,
    button: str = "left",
    hold_seconds: float = 0.02,
    settle_seconds: float = 0.01,
) -> None:
    """Move to ``(x, y)`` and perform a frame-safe click via SendInput."""
    btn = str(button).lower()
    if btn == "left":
        down_flag, up_flag = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    elif btn == "right":
        down_flag, up_flag = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    else:
        raise ValueError(f"Unsupported mouse button {button!r}.")

    move(x, y)
    if settle_seconds > 0:
        time.sleep(settle_seconds)
    _send(_Input(type=INPUT_MOUSE, mi=_MouseInput(0, 0, 0, down_flag, 0, 0)), f"{btn}_down")
    try:
        if hold_seconds > 0:
            time.sleep(hold_seconds)
    finally:
        _send(_Input(type=INPUT_MOUSE, mi=_MouseInput(0, 0, 0, up_flag, 0, 0)), f"{btn}_up")


def drag(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    duration: float = 0.5,
    step_hz: float = 60.0,
) -> None:
    """Smoothly drag the left mouse button from ``(x1, y1)`` to ``(x2, y2)`` via SendInput."""
    dur = max(0.05, min(5.0, float(duration)))
    steps = max(4, int(round(dur * step_hz)))
    bounds = virtual_screen_bounds()
    flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK

    sx, sy = to_absolute_coords(x1, y1, bounds)
    _send(_Input(type=INPUT_MOUSE, mi=_MouseInput(sx, sy, 0, flags, 0, 0)), "drag_start_move")
    time.sleep(0.015)
    _send(_Input(type=INPUT_MOUSE, mi=_MouseInput(0, 0, 0, MOUSEEVENTF_LEFTDOWN, 0, 0)), "drag_down")
    try:
        time.sleep(0.02)
        started = time.perf_counter()
        for step in range(1, steps + 1):
            t = step / float(steps)
            # Gentle ease-out avoids violent Unity scroll-rect fling on release.
            eased = 1.0 - (1.0 - t) * (1.0 - t)
            cx = x1 + (x2 - x1) * eased
            cy = y1 + (y2 - y1) * eased
            nx, ny = to_absolute_coords(cx, cy, bounds)
            _send(_Input(type=INPUT_MOUSE, mi=_MouseInput(nx, ny, 0, flags, 0, 0)), "drag_move")
            target_t = started + dur * t
            remain = target_t - time.perf_counter()
            if remain > 0.001:
                time.sleep(remain)
        time.sleep(0.02)
    finally:
        _send(_Input(type=INPUT_MOUSE, mi=_MouseInput(0, 0, 0, MOUSEEVENTF_LEFTUP, 0, 0)), "drag_up")


def scroll(clicks: int, x: float | None = None, y: float | None = None) -> None:
    """Turn the mouse wheel via SendInput (positive = up, negative = down)."""
    if x is not None and y is not None:
        move(x, y)
        time.sleep(0.01)
    delta = int(clicks) * WHEEL_DELTA
    # mouseData is DWORD (unsigned 32-bit); mask negative wheel deltas cleanly.
    data = delta & 0xFFFFFFFF
    _send(_Input(type=INPUT_MOUSE, mi=_MouseInput(0, 0, data, MOUSEEVENTF_WHEEL, 0, 0)), "mouse_wheel")


def normalise_key(key: str) -> str:
    cleaned = str(key or "").strip().lower()
    normalized = KEY_ALIASES.get(cleaned, cleaned)
    if normalized not in KEY_SCANCODES:
        raise ValueError(f"Unsupported key {key!r}; allowed keys are intentionally limited.")
    return normalized


def _send_key(normalized: str, *, release: bool = False) -> None:
    scan, extended = KEY_SCANCODES[normalized]
    flags = KEYEVENTF_SCANCODE
    if extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    if release:
        flags |= KEYEVENTF_KEYUP
    _send(
        _Input(type=INPUT_KEYBOARD, ki=_KeybdInput(0, scan, flags, 0, 0)),
        f"key_{normalized}_{'up' if release else 'down'}",
    )


def press_key(key: str, *, hold_seconds: float = 0.025) -> str:
    """Press and release one allowlisted key via hardware scan-code SendInput."""
    normalized = normalise_key(key)
    _send_key(normalized, release=False)
    try:
        if hold_seconds > 0:
            time.sleep(hold_seconds)
    finally:
        _send_key(normalized, release=True)
    return normalized


def hold_keys(
    keys: list[str],
    seconds: float,
    *,
    check_focus: Callable[[], bool] | None = None,
) -> list[str]:
    """Hold one or more allowlisted keys simultaneously using hardware scan codes."""
    unique_keys = list(dict.fromkeys(normalise_key(k) for k in keys))
    if not unique_keys:
        raise ValueError("keys must be non-empty.")
    pressed: list[str] = []
    try:
        for key in unique_keys:
            _send_key(key, release=False)
            pressed.append(key)
        deadline = time.monotonic() + max(0.0, float(seconds))
        while time.monotonic() < deadline:
            if check_focus is not None and not check_focus():
                raise RuntimeError("Game lost focus; movement keys released early.")
            time.sleep(min(0.02, max(0.0, deadline - time.monotonic())))
    finally:
        release_errors = []
        for key in reversed(pressed):
            try:
                _send_key(key, release=True)
            except RuntimeError as exc:
                release_errors.append(str(exc))
        if release_errors:
            raise RuntimeError("; ".join(release_errors))
    return unique_keys
