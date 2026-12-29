"""Window-scoped desktop MCP tools for the Windows Brown Dust II client."""

from __future__ import annotations

import io
import os
import re
import time
from typing import Any

import psutil
import win32con
import win32gui
import win32process
try:
    import dual_system
    import fast_vision
    import screen_ops
    import win_input
except ImportError:  # loaded by path from a different working directory
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import dual_system
    import fast_vision
    import screen_ops
    import win_input
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.utilities.types import Image

# Keep window metrics in physical pixels so capture regions, OCR boxes and
# clicks all agree even when the host process is not DPI-aware. Fails silently
# when the host already set an awareness level.
try:
    import ctypes as _ctypes
    _ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:  # already set by the host, or no shcore on this Windows
    pass


GAME_TITLE = "BrownDust II"
GAME_PROCESS_NAMES = {"browndustii", "browndust2"}
WINDOW_CLOSE_TIMEOUT_SECONDS = 2.0
GAME_URI = "browndust2:games/10000002?usn=0"

mcp = FastMCP(
    "Brown Dust II local control",
    instructions=(
        "Detects Brown Dust II by process first, then controls only its verified visible window. "
        "Coordinates for click_bd2 are relative to the latest screenshot "
        "returned by capture_bd2. Use short, observed action steps and inspect the result."
    ),
)


def _normalise_name(value: str) -> str:
    """Normalise executable and window names across spacing/punctuation variants."""
    stem = os.path.splitext(os.path.basename(value))[0]
    return re.sub(r"[^a-z0-9]", "", stem.lower())


def _find_game_processes() -> list[dict[str, Any]]:
    """Find Brown Dust II by its process executable, independent of window state."""
    matches: list[dict[str, Any]] = []
    for process in psutil.process_iter(["pid", "name", "exe"]):
        try:
            info = process.info
            name = info.get("name") or ""
            exe = info.get("exe") or ""
            if _normalise_name(name) not in GAME_PROCESS_NAMES and _normalise_name(exe) not in GAME_PROCESS_NAMES:
                continue
            matches.append({"pid": info["pid"], "process_name": name, "executable": exe or None})
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return matches


def _find_game_window() -> tuple[int, int]:
    processes = _find_game_processes()
    game_pids = {process["pid"] for process in processes}
    matches: list[tuple[int, int]] = []

    def collect(hwnd: int, _extra: Any) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        _thread_id, pid = win32process.GetWindowThreadProcessId(hwnd)
        if pid not in game_pids:
            return True
        if _normalise_name(win32gui.GetWindowText(hwnd)) in GAME_PROCESS_NAMES:
            matches.append((hwnd, pid))
        return True

    win32gui.EnumWindows(collect, None)
    if not matches:
        if processes:
            raise GameWindowNotFound(
                f"{GAME_TITLE} process is running (pid {processes[0]['pid']}), but no visible game window was found."
            )
        raise GameWindowNotFound(f"No {GAME_TITLE} process was found.")
    if len(matches) > 1:
        raise RuntimeError(
            f"Found {len(matches)} visible {GAME_TITLE} windows for the matching game process; refusing to guess."
        )
    return matches[0]


class GameWindowNotFound(RuntimeError):
    """Raised when no verified Brown Dust II window is visible."""


def _client_bounds(hwnd: int) -> tuple[int, int, int, int]:
    left, top, right, bottom = win32gui.GetClientRect(hwnd)
    screen_left, screen_top = win32gui.ClientToScreen(hwnd, (left, top))
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        raise RuntimeError("The Brown Dust II client area has no capturable size.")
    return screen_left, screen_top, width, height


def _focus_game(hwnd: int) -> None:
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    win32gui.SetForegroundWindow(hwnd)
    time.sleep(0.15)
    if win32gui.GetForegroundWindow() != hwnd:
        raise RuntimeError("Could not focus Brown Dust II; no input was sent.")


@mcp.tool()
def get_bd2_state() -> dict[str, Any]:
    """Check the game process first, then report any matching visible game window."""
    processes = _find_game_processes()
    if not processes:
        return {
            "running": False,
            "process_running": False,
            "window_available": False,
            "reason": f"No process matching {sorted(GAME_PROCESS_NAMES)} was found.",
        }
    try:
        hwnd, pid = _find_game_window()
        left, top, width, height = _client_bounds(hwnd)
        return {
            "running": True,
            "process_running": True,
            "window_available": True,
            "processes": processes,
            "pid": pid,
            "title": GAME_TITLE,
            "foreground": win32gui.GetForegroundWindow() == hwnd,
            "client_origin": {"x": left, "y": top},
            "client_size": {"width": width, "height": height},
        }
    except GameWindowNotFound as exc:
        return {
            "running": True,
            "process_running": True,
            "window_available": False,
            "processes": processes,
            "reason": str(exc),
        }


@mcp.tool()
def launch_bd2() -> dict[str, Any]:
    """Start the registered Brown Dust II Windows client; startup may take a while."""
    processes = _find_game_processes()
    if processes:
        try:
            hwnd, pid = _find_game_window()
            return {"launch_requested": False, "already_open": True, "window_available": True, "pid": pid}
        except GameWindowNotFound as exc:
            return {
                "launch_requested": False,
                "already_open": True,
                "window_available": False,
                "processes": processes,
                "message": str(exc),
            }
    try:
        hwnd, pid = _find_game_window()
        return {"launch_requested": False, "already_open": True, "window_available": True, "pid": pid}
    except GameWindowNotFound:
        pass
    os.startfile(GAME_URI)  # Windows protocol handler registered by the game launcher.
    return {
        "launch_requested": True,
        "message": "The game launcher was opened. Poll get_bd2_state and capture_bd2 while it loads.",
    }


def _grab_client(
    left: int, top: int, width: int, height: int, *, hwnd: int | None = None
):
    """Fast RGB capture of the client area (hwnd-targeted PrintWindow -> BitBlt -> ImageGrab)."""
    return fast_vision.grab_region(left, top, width, height, hwnd=hwnd)


@mcp.tool()
def capture_bd2() -> Image:
    """Capture the Brown Dust II client area as an image for visual inspection."""
    hwnd, _pid = _find_game_window()
    _focus_game(hwnd)
    left, top, width, height = _client_bounds(hwnd)
    image = _grab_client(left, top, width, height, hwnd=hwnd)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return Image(data=buffer.getvalue(), format="png")


@mcp.tool()
def click_bd2(x: int, y: int) -> dict[str, Any]:
    """Click one point in the game client, using coordinates from its latest screenshot."""
    hwnd, _pid = _find_game_window()
    _focus_game(hwnd)
    left, top, width, height = _client_bounds(hwnd)
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError(f"Point ({x}, {y}) is outside the client area ({width}x{height}).")
    win_input.click(left + x, top + y)
    return {"clicked": True, "client_point": {"x": x, "y": y}}


@mcp.tool()
def drag_bd2(x1: int, y1: int, x2: int, y2: int, duration: float = 0.6) -> dict[str, Any]:
    """Hold the left mouse button and drag between two points in the game client.

    Coordinates are relative to the latest capture_bd2 image. Used for dragging a
    horizontal cassette row left/right, and for scrolling the vertical section
    list by dragging its content. Wheel scrolling (scroll_bd2) is only a fine
    adjustment of about 1 pixel per notch.
    """
    hwnd, _pid = _find_game_window()
    _focus_game(hwnd)
    left, top, width, height = _client_bounds(hwnd)
    for label, x, y in (("start", x1, y1), ("end", x2, y2)):
        if not (0 <= x < width and 0 <= y < height):
            raise ValueError(
                f"Drag {label} point ({x}, {y}) is outside the client area ({width}x{height})."
            )
    if not 0 < duration <= 5:
        raise ValueError("duration must be greater than 0 and at most 5 seconds.")
    win_input.drag(left + x1, top + y1, left + x2, top + y2, duration=duration)
    return {
        "dragged": True,
        "from": {"x": x1, "y": y1},
        "to": {"x": x2, "y": y2},
        "delta": {"x": x2 - x1, "y": y2 - y1},
        "duration": duration,
    }


@mcp.tool()
def scroll_bd2(clicks: int, x: int | None = None, y: int | None = None) -> dict[str, Any]:
    """Turn the mouse wheel over a point in the game client.

    Positive clicks scroll up, negative scroll down. Coordinates are relative
    to the latest capture_bd2 image; omit x/y to use the client-area centre.
    """
    hwnd, _pid = _find_game_window()
    _focus_game(hwnd)
    left, top, width, height = _client_bounds(hwnd)
    px = width // 2 if x is None else x
    py = height // 2 if y is None else y
    if not (0 <= px < width and 0 <= py < height):
        raise ValueError(f"Scroll point ({px}, {py}) is outside the client area ({width}x{height}).")
    if clicks == 0 or abs(clicks) > 20:
        raise ValueError("clicks must be a non-zero integer between -20 and 20.")
    win_input.scroll(clicks, left + px, top + py)
    return {"scrolled": clicks, "client_point": {"x": px, "y": py}}


@mcp.tool()
def move_bd2(x: int, y: int) -> dict[str, Any]:
    """Move the mouse pointer to a point in the game client without clicking.

    Coordinates are relative to the latest capture_bd2 image. Use it to hover a
    cassette or control before clicking it.
    """
    hwnd, _pid = _find_game_window()
    _focus_game(hwnd)
    left, top, width, height = _client_bounds(hwnd)
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError(f"Point ({x}, {y}) is outside the client area ({width}x{height}).")
    win_input.move(left + x, top + y)
    return {"moved": True, "client_point": {"x": x, "y": y}}


@mcp.tool()
def press_bd2_key(key: str) -> dict[str, Any]:
    """Send one allowlisted key directly to the focused game window."""
    normalized = win_input.normalise_key(key)
    hwnd, _pid = _find_game_window()
    _focus_game(hwnd)
    win_input.press_key(normalized)
    return {"sent": normalized}


@mcp.tool()
def close_bd2_window() -> dict[str, Any]:
    """Request a normal Windows close of the Brown Dust II window; never force-kill it."""
    hwnd, pid = _find_game_window()
    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    deadline = time.monotonic() + WINDOW_CLOSE_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if not win32gui.IsWindow(hwnd):
            return {"close_requested": True, "window_closed": True, "pid": pid}
        time.sleep(0.1)
    return {
        "close_requested": True,
        "window_closed": False,
        "message": "The window is still present; capture it and inspect for an in-game confirmation dialog.",
        "pid": pid,
    }


# ---------------------------------------------------------------------------
# Cassette selection page (游戏卡珍藏集): local OCR + geometry closed loop.
#
# Ideas and reference constants reimplemented (not copied) from the GPL-3.0
# YES-BD2 project: cartridge_collection.py (OCR finds the ROW HEADER, card
# positions come from fixed geometry on a 1920x1080 reference frame, two reads
# must agree before a press), PVPTask.py (scroll/read loop, re-press when the
# collection page is still up), ocr_reread.py (bordered + enlarged reread of a
# small box), ocr_size.py (never shrink a frame before OCR).  Added here:
# a horizontal carousel loop with an OCR-derived pitch, vertical content-area
# dragging instead of wheel notches, and independent x/y scaling.
# ---------------------------------------------------------------------------

CASSETTE_REF_W = 1920.0
CASSETTE_REF_H = 1080.0
# Fixed section order on the page. Each entry: (canonical name, match keys).
# 2026-12-06 revamp: 活动游戏卡 was merged into 角色游戏卡 (now 19 cards, with
# theme pills 学校/现代/公司/未来/武侠/童话); 生活玩法游戏卡带 is the last row.
CASSETTE_SECTIONS = (
    ("店长游戏卡", ("店长", "manager", "shop")),
    ("剧情游戏卡", ("剧情", "story", "main")),
    ("角色游戏卡", ("角色", "character", "char")),
    ("战斗玩法游戏卡带", ("战斗玩法", "战斗", "battle", "pvp")),
    ("生活玩法游戏卡带", ("生活玩法", "生活", "life")),
)
# Sections that existed before the revamp; asking for them gets a hint instead
# of a bare "unknown section".
CASSETTE_RETIRED_SECTIONS = {"活动游戏卡": "角色游戏卡", "活动": "角色游戏卡", "event": "角色游戏卡"}
CASSETTE_TITLE_KEYS = ("游戏卡珍藏集", "游戏卡珍藏")
CASSETTE_CARD_PITCH_REF = 280.0   # horizontal distance between cartridges (1920 ref)
CASSETTE_CLICK_DX_REF = 31.0      # number badge -> a verified point on the cover
CASSETTE_CLICK_DY_REF = 58.0
CASSETTE_NUMBER_TOP_REF = 18.0    # number badge band below a row header (1080 ref)
CASSETTE_NUMBER_BOTTOM_REF = 135.0
CASSETTE_HEADER_AGREE_REF = 15.0  # two header reads must agree (1080 ref)
CASSETTE_OCR_MIN_SCORE = 0.60
CASSETTE_OCR_LONE_DIGIT_SCORE = 0.82
_FAST_OCR = fast_vision.FastOcrEngine()
_TEMPLATES = fast_vision.TemplateStore()


def _cassette_engine():
    """Lazily build the CPU-tuned local OCR engine (det_limit_type='max', no cls)."""
    return _FAST_OCR._get_engine()


def _cassette_norm(text: str) -> str:
    return "".join(str(text).lower().split())


def _cassette_ocr(
    image, *, origin=(0, 0), scale=1.0, border=0, rec_only: bool = False
) -> list[dict[str, Any]]:
    """OCR a cropped PIL image via FastOcrEngine; return boxes in client pixels."""
    return _FAST_OCR.run(
        image, origin=origin, scale=scale, border=border, rec_only=rec_only
    )


def _cassette_header_score(text: str, name: str, keys) -> int:
    """Rank a text box: 2 = row header, 1 = weak header, 0 = not a header.

    Headers read like ``角色游戏卡19/19`` or ``战斗玩法游戏卡带6/6可体验…``.  The
    2026-12 revamp added subtitles such as ``「棕色尘埃2」主线剧情游戏卡`` and
    ``「棕色尘埃2」过往剧情游戏卡``; they sit on the same line as the header above
    and contain a section name, so a plain substring match picks the wrong row.
    A real header starts with the section name and/or carries an ``N/M`` count.
    """
    norm_name = _cassette_norm(name)
    has_count = "/" in text
    if text.startswith(norm_name):
        return 2 if has_count else 1
    if has_count and any(_cassette_norm(key) in text for key in keys):
        return 1
    return 0


def _cassette_parse_page(image) -> dict[str, Any]:
    """Read the collection title and the visible row headers from one frame."""
    w, h = image.size
    sx, sy = w / CASSETTE_REF_W, h / CASSETTE_REF_H
    # One narrow left column holds both the page title and every section header.
    strip = image.crop((0, 0, min(w, round(0.40 * w)), h))
    boxes = _cassette_ocr(strip)
    on_page = any(
        any(key in box["text"] for key in CASSETTE_TITLE_KEYS) for box in boxes
    )
    headers: dict[int, dict[str, float]] = {}
    for index, (name, keys) in enumerate(CASSETTE_SECTIONS):
        best: tuple[int, dict[str, Any]] | None = None
        for box in boxes:
            score = _cassette_header_score(box["text"], name, keys)
            if score and (best is None or score > best[0]):
                best = (score, box)
        if best is not None:
            headers[index] = {"x_left": best[1]["x"], "y_middle": best[1]["cy"]}
    return {
        "client_size": {"width": w, "height": h},
        "on_collection_page": on_page,
        "headers": headers,
        "sx": sx, "sy": sy,
    }


def _cassette_read_numbers(image, header_y: float, sx: float, sy: float) -> dict[str, Any] | None:
    """Read the number badges of one row; fit an evenly spaced grid to them.

    A full-width band enlarged as one picture is scaled back down by the OCR
    text detector on wide clients, so it is split into overlapping tiles that
    are enlarged separately. A tile that reads nothing is retried with a
    border, the way ocr_reread.py recovers text touching an image edge.
    """
    w, h = image.size
    y0 = int(max(0, header_y + CASSETTE_NUMBER_TOP_REF * sy))
    y1 = int(min(h, header_y + CASSETTE_NUMBER_BOTTOM_REF * sy))
    if y1 - y0 < 12:
        return None
    band = image.crop((0, y0, w, y1))
    tiles: list[tuple[int, Any]] = []
    x = 0
    while x < w:
        x2 = min(w, x + 900)
        tiles.append((x, band.crop((x, 0, x2, band.height))))
        if x2 >= w:
            break
        x = x2 - 120  # overlap so a badge on a seam is still read whole

    def badges(boxes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        reads = []
        for box in boxes:
            digits = re.sub(r"\D", "", box["raw"])
            if not digits:
                continue
            number = int(digits)
            if not 1 <= number <= 99:
                continue
            threshold = (
                CASSETTE_OCR_LONE_DIGIT_SCORE if len(digits) == 1
                else CASSETTE_OCR_MIN_SCORE
            )
            if box["score"] < threshold:
                continue
            reads.append({
                "number": number, "x": box["x"], "y": box["cy"],
                "score": box["score"],
            })
        return reads

    first_pass: list[tuple[int, Any, list[dict[str, Any]]]] = []
    for tile_x, tile in tiles:
        first_pass.append((
            tile_x, tile, badges(_cassette_ocr(tile, origin=(tile_x, y0), scale=2.0))
        ))
    if not any(reads for _x, _tile, reads in first_pass):
        return None  # icon-marked row: no Arabic badges anywhere on the band
    found: list[dict[str, Any]] = []
    for tile_x, tile, reads in first_pass:
        if not reads:
            reads = badges(_cassette_ocr(tile, origin=(tile_x, y0), scale=2.0, border=16))
        found.extend(reads)
    found.sort(key=lambda d: -d["score"])
    unique: list[dict[str, Any]] = []
    for item in found:
        if any(
            item["number"] == other["number"] and abs(item["x"] - other["x"]) < 20
            for other in unique
        ):
            continue  # the same badge read in two overlapping tiles
        unique.append(item)
    # One badge cannot define a grid; extrapolating from it would click blindly.
    if len(unique) < 2:
        return None
    unique.sort(key=lambda d: d["x"])

    # Median of pairwise slopes is robust to a stray cover digit or a missed badge.
    deltas = []
    for first, second in zip(unique, unique[1:]):
        gap = second["number"] - first["number"]
        if gap > 0:
            deltas.append((second["x"] - first["x"]) / gap)
    pitch = sorted(deltas)[len(deltas) // 2] if deltas else CASSETTE_CARD_PITCH_REF * sx
    if pitch <= 0:
        pitch = CASSETTE_CARD_PITCH_REF * sx
    bases = sorted(item["x"] - pitch * item["number"] for item in unique)
    base = bases[len(bases) // 2]
    clean = [
        item for item in unique
        if abs((item["x"] - pitch * item["number"]) - base) <= 0.35 * pitch
    ]
    if not clean:
        return None
    return {
        "numbers": sorted(item["number"] for item in clean),
        "badges": clean,
        "pitch": round(pitch, 2),
        "base": round(base, 2),
        "badge_y": round(sorted(item["y"] for item in clean)[len(clean) // 2], 1),
    }


def _cassette_resolve_section(text: str) -> int | None:
    value = _cassette_norm(text)
    for index, (name, keys) in enumerate(CASSETTE_SECTIONS):
        if value == _cassette_norm(name) or any(_cassette_norm(k) in value for k in keys):
            return index
    return None


def _cassette_drag(left: int, top: int, x1: float, y1: float, x2: float, y2: float) -> None:
    win_input.drag(left + x1, top + y1, left + x2, top + y2, duration=0.8)
    time.sleep(0.55)  # let the Unity scroll momentum settle before re-reading


@mcp.tool()
def select_bd2_cassette(
    section: str,
    number: int,
    dry_run: bool = False,
    max_steps: int = 12,
) -> dict[str, Any]:
    """Locate and enter one cassette on the 游戏卡珍藏集 page, entirely locally.

    Call this only after the collection page is open. ``section`` accepts a full
    name (剧情游戏卡, 角色游戏卡, 战斗玩法游戏卡带, ...), a short name (剧情,
    角色, 战斗, 店长, 生活) or an English alias (story, character, battle,
    manager, life); ``number`` is the 1-based badge on the cartridge. After the
    2026-12 revamp there is no 活动游戏卡 row any more — event cartridges live in
    角色游戏卡, which also has theme pills (学校/现代/公司/未来/武侠/童话); clear
    any active pill before calling, or the tool answers ``row_filtered``.
    Internally it OCRs the row headers and number badges, computes
    the target from a fitted evenly spaced grid, drags the vertical section list
    and the horizontal row until the target is in a safe area, waits for two
    agreeing reads, then clicks. No screenshot has to be sent to the agent.
    ``dry_run`` locates without clicking. On failure, ``ok`` is false and
    ``reason`` says what to inspect with capture_bd2.
    """
    index = _cassette_resolve_section(section)
    if index is None:
        retired = CASSETTE_RETIRED_SECTIONS.get(_cassette_norm(section))
        if retired:
            raise ValueError(
                f"{section!r} is gone after the 2026-12 revamp: 活动游戏卡 was "
                f"merged into {retired}. Ask for {retired} and use its number "
                f"badges, or narrow it with the theme pills on that row."
            )
        raise ValueError(
            f"Unknown cassette section {section!r}; expected one of "
            + ", ".join(name for name, _keys in CASSETTE_SECTIONS)
        )
    if number < 1:
        raise ValueError("number must be a positive 1-based cartridge index.")
    max_steps = max(2, min(int(max_steps), 24))

    hwnd, _pid = _find_game_window()
    _focus_game(hwnd)
    left, top, width, height = _client_bounds(hwnd)
    target_name = f"{CASSETTE_SECTIONS[index][0]}{number}"
    steps: list[dict[str, Any]] = []
    last_state: dict[str, Any] = {}
    signature = None
    stagnant = 0
    recenter = 0

    for _step in range(max_steps):
        image = _grab_client(left, top, width, height, hwnd=hwnd)
        page = _cassette_parse_page(image)
        last_state = {
            "on_collection_page": page["on_collection_page"],
            "visible_sections": [
                CASSETTE_SECTIONS[i][0] for i in sorted(page["headers"])
            ],
        }
        if not page["on_collection_page"]:
            return {
                "ok": False, "reason": "not_on_collection_page", "target": target_name,
                "message": "游戏卡珍藏集 title was not read; open the page first.",
                "steps": steps, "state": last_state,
            }

        sx, sy = page["sx"], page["sy"]
        headers = page["headers"]
        if index not in headers:
            visible = sorted(headers)
            go_down = not visible or index < min(visible)
            y1, y2 = (0.15 * height, 0.90 * height) if go_down else (0.90 * height, 0.15 * height)
            _cassette_drag(left, top, 0.60 * width, y1, 0.60 * width, y2)
            steps.append({"action": "drag_vertical", "direction": "down" if go_down else "up"})
            sig = ("v", tuple(visible))
            stagnant = stagnant + 1 if sig == signature else 0
            signature = sig
            if stagnant >= 2:
                return {
                    "ok": False, "reason": "section_unreachable", "target": target_name,
                    "message": "The section list stopped moving before the row appeared.",
                    "steps": steps, "state": last_state,
                }
            continue

        header_y = headers[index]["y_middle"]
        grid = _cassette_read_numbers(image, header_y, sx, sy)
        if grid is None:
            # A row near an edge has its covers (and badges) cut off by the
            # screen: bring it toward the middle and read again, the way
            # cartridge_collection.py's CARD_LOWEST_Y guard does.
            near_edge = header_y < 0.14 * height or header_y > 0.68 * height
            if near_edge and recenter < 3:
                go_down = header_y < 0.14 * height
                y1, y2 = (
                    (0.30 * height, 0.65 * height) if go_down
                    else (0.65 * height, 0.30 * height)
                )
                _cassette_drag(left, top, 0.60 * width, y1, 0.60 * width, y2)
                recenter += 1
                steps.append({"action": "recenter_row", "direction": "down" if go_down else "up"})
                continue
            return {
                "ok": False, "reason": "numbers_unreadable", "target": target_name,
                "message": (
                    "No Arabic number badges were read on this row. Rows such as "
                    "战斗玩法/生活玩法 mark cartridges with icons instead of "
                    "numbers and are not supported yet; inspect with capture_bd2."
                ),
                "steps": steps, "state": last_state,
            }
        last_state.update({
            "section_header_y": round(header_y, 1),
            "visible_numbers": grid["numbers"],
            "pitch": grid["pitch"],
        })
        numbers = grid["numbers"]
        if number not in numbers and any(
            b - a > 1 for a, b in zip(numbers, numbers[1:])
        ):
            # 角色游戏卡 carries theme pills (学校/现代/公司/未来/武侠/童话). With a
            # pill active the row is compacted to that theme only, so the fitted
            # grid no longer maps numbers to positions and a click would open the
            # wrong cartridge. Refuse instead of guessing.
            return {
                "ok": False, "reason": "row_filtered", "target": target_name,
                "message": (
                    "This row is filtered by a theme pill, so the number badges "
                    "are sparse and positions cannot be trusted. Click the "
                    "highlighted pill on the row header line to clear the filter, "
                    "then retry. If no pill looks highlighted, the gap was OCR "
                    "jitter: capture_bd2 and check the row by eye."
                ),
                "visible_numbers": numbers, "steps": steps, "state": last_state,
            }
        target_x = grid["base"] + grid["pitch"] * number
        click_x = target_x + CASSETTE_CLICK_DX_REF * sx
        click_y = grid["badge_y"] + CASSETTE_CLICK_DY_REF * sy
        margin = 0.01 * width + 8
        row_y = min(0.88 * height, max(0.12 * height, header_y + 120 * sy))

        if click_x > width - margin or click_x < margin:
            # Long step when the target is far away, short step near the edge,
            # so the feedback loop cannot overshoot and oscillate.
            want_left = click_x > width - margin
            distance = abs(click_x - 0.60 * width)
            span = 0.80 * width if distance > 0.75 * width else 0.32 * width
            x1, x2 = (
                (0.90 * width, 0.90 * width - span) if want_left
                else (0.10 * width, 0.10 * width + span)
            )
            _cassette_drag(left, top, x1, row_y, x2, row_y)
            direction = "left" if want_left else "right"
            steps.append({
                "action": "drag_row", "direction": direction,
                "span": round(span), "target_x": round(target_x),
            })
        elif not 20 <= click_y <= height - 20:
            go_down = click_y < 20
            y1, y2 = (0.15 * height, 0.90 * height) if go_down else (0.90 * height, 0.15 * height)
            _cassette_drag(left, top, 0.60 * width, y1, 0.60 * width, y2)
            steps.append({"action": "drag_vertical", "direction": "down" if go_down else "up"})
            direction = "vertical"
        else:
            direction = None

        if direction is not None:
            sig = ("h", direction, tuple(grid["numbers"]), grid["base"])
            stagnant = stagnant + 1 if sig == signature else 0
            signature = sig
            if stagnant >= 2:
                return {
                    "ok": False, "reason": "target_unreachable", "target": target_name,
                    "message": "The row stopped moving; the requested number may not exist.",
                    "steps": steps, "state": last_state,
                }
            continue

        # Two agreeing header reads: do not press while a scroll is still settling.
        time.sleep(0.30)
        confirm = _cassette_parse_page(
            _grab_client(left, top, width, height, hwnd=hwnd)
        )
        confirmed = confirm["headers"].get(index)
        if (
            not confirm["on_collection_page"]
            or confirmed is None
            or abs(confirmed["y_middle"] - header_y) > CASSETTE_HEADER_AGREE_REF * sy
        ):
            steps.append({"action": "wait_unsteady"})
            continue

        point = {"x": round(click_x), "y": round(click_y)}
        result = {
            "ok": True,
            "target": target_name,
            "located": True,
            "click_point": point,
            "client_size": page["client_size"],
            "visible_numbers": grid["numbers"],
            "section_header_y": round(header_y, 1),
            "pitch": grid["pitch"],
            "steps": steps,
        }
        if dry_run:
            result["entered"] = False
            result["dry_run"] = True
            return result

        win_input.click(left + point["x"], top + point["y"])
        time.sleep(0.8)
        after = _cassette_parse_page(
            _grab_client(left, top, width, height, hwnd=hwnd)
        )
        if after["on_collection_page"]:
            # A swallowed press leaves the shelf up; one retry, then report.
            win_input.click(left + point["x"], top + point["y"])
            time.sleep(0.8)
            after = _cassette_parse_page(
                _grab_client(left, top, width, height, hwnd=hwnd)
            )
            steps.append({"action": "click", "repressed": True})
        else:
            steps.append({"action": "click", "repressed": False})
        result["entered"] = not after["on_collection_page"]
        if not result["entered"]:
            result["reason"] = "still_on_collection_page"
            result["message"] = "The page is still up after two presses; inspect with capture_bd2."
        return result

    return {
        "ok": False, "reason": "step_limit", "target": target_name,
        "message": "The locate loop hit its step limit before the target was safe to click.",
        "steps": steps, "state": last_state,
    }


# ---------------------------------------------------------------------------
# Field skill bar (右下角技能栏): local brightness readout for slots 1..5.
#
# SC taught that a lit (white) skill can be pressed and a dimmed (grey) one
# cannot, and that this must be checked before every skill press. The game caps
# a disabled icon's whites at roughly grey 190 while an enabled icon keeps
# near-pure-white strokes at 255. Measured on three frames (two SC crops and
# one live full-client frame), the share of pixels brighter than 210 is 0.0%
# for every disabled icon and >= 13.7% for every enabled one: zero overlap.
# Mean brightness and p90 are NOT used for the decision, because a bright
# stone-floor background lifted one disabled icon's p90 to 187. They are
# returned as diagnostics only.
#
# Slot numbers are screen positions, never skill names: SC's arrangement may
# differ from other players'/YES-BD2's, so no skill meaning is assumed here.
# ---------------------------------------------------------------------------

SKILL_REF_W = 1536.0
SKILL_REF_H = 864.0
# The golden "skill group 2" button anchors the whole radial layout. Offsets
# below are (dx, dy, radius) of slots 1..5 relative to that anchor, measured
# on a 1536x864 client frame (SC's crop origin was (1056, 526)).
SKILL_REF_GROUP2 = (1396.0, 809.0)
SKILL_GROUP_RADIUS_REF = 20.0
SKILL_GROUP_PITCH_REF = 60.0
SKILL_REF_SLOTS = {
    1: (-138.0, -10.0, 38.0),
    2: (-173.0, -99.0, 38.0),
    3: (-137.0, -180.0, 33.0),
    4: (-51.0, -218.0, 38.0),
    5: (39.0, -176.0, 34.0),
}
SKILL_ROI_INNER = 0.78      # ignore the outer ring and the white number chips
SKILL_WHITE_LEVEL = 210     # near-pure-white stroke test
SKILL_BRIGHT_MIN = 5.0      # >= 5% white pixels -> lit (measured min 13.7%)
SKILL_DARK_MAX = 2.0        # <= 2% white pixels -> dim (measured max 0.0%)


def _skill_find_anchor(rgb, width: int, height: int):
    """Locate the golden skill-group button and normalise it to group 2."""
    import cv2
    import numpy as np

    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    sx = width / SKILL_REF_W
    sy = height / SKILL_REF_H
    ui_scale = min(sx, sy)
    expected_x = SKILL_REF_GROUP2[0] * sx
    expected_y = SKILL_REF_GROUP2[1] * sy
    # The button is drawn at a fixed size for the client scale. Other golden
    # blobs in the same corner (quest markers, hint bubbles, sunlit desert sand)
    # either have a smaller radius or merge with bright yellow ground when the
    # HSV band is too wide (measured 2026-12-14 on 剧情5 亚拉里克城: the opaque
    # button stays at H≈23, S≈181-204, V≈206-255 while sunlit sand sits at
    # H≈14-21, S≈119-174). Search only the bottom-right skill-group strip and
    # try the tight opaque-gold pass first before falling back to the wider band.
    expected_radius = SKILL_GROUP_RADIUS_REF * ui_scale
    min_radius = expected_radius * 0.70
    max_radius = expected_radius * 1.35
    step = SKILL_GROUP_PITCH_REF * ui_scale
    y_min = int(height * 0.85)
    x_min = int(width * 0.80)
    max_y_err = 0.045 * height
    max_dist = 0.08 * min(width, height)

    def _search(mask: np.ndarray):
        m = mask.copy()
        m[:y_min, :] = 0
        m[:, :x_min] = 0
        count, _labels, stats, centers = cv2.connectedComponentsWithStats(m)
        best = None
        for i in range(1, count):
            x, y, bw, bh, area = stats[i]
            if area < 80 or not (0.65 <= bw / max(1, bh) <= 1.55):
                continue
            radius = float((bw + bh) / 4.0)
            if not (min_radius <= radius <= max_radius):
                continue
            cx, cy = float(centers[i][0]), float(centers[i][1])
            if abs(cy - expected_y) > max_y_err:
                continue
            # The selected group may be 1, 2 or 3; fold the offset back to group 2
            # so a different selected group never shifts the whole layout.
            k = int(round((cx - expected_x) / step))
            if abs(k) > 1:
                continue
            gx = float(cx - k * step)
            distance = float(abs(gx - expected_x) + abs(cy - expected_y))
            if distance > max_dist:
                continue
            if best is None or distance < best["distance"]:
                best = {
                    "x": gx, "y": cy, "radius": radius,
                    # Derive radial slot scale from client geometry rather than
                    # blob radius so anti-aliased halo trimming never shifts slots.
                    "scale": float(ui_scale),
                    "selected_group": k + 2,
                    "distance": distance,
                }
        return best

    tight = (
        (hsv[:, :, 0] >= 20) & (hsv[:, :, 0] <= 30)
        & (hsv[:, :, 1] > 165) & (hsv[:, :, 2] > 180)
    ).astype(np.uint8)
    best = _search(tight)
    if best is not None:
        return best

    broad = (
        (hsv[:, :, 0] >= 15) & (hsv[:, :, 0] <= 40)
        & (hsv[:, :, 1] > 120) & (hsv[:, :, 2] > 140)
    ).astype(np.uint8)
    return _search(broad)


def _skill_analyse(rgb, width: int, height: int, anchor: dict[str, Any]) -> dict[str, Any]:
    """Pure brightness readout, separated from capture so it can be tested offline."""
    import cv2
    import numpy as np

    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    yy, xx = np.ogrid[:height, :width]
    scale = anchor["scale"]
    skills: list[dict[str, Any]] = []
    for slot in range(1, 6):
        dx, dy, radius_ref = SKILL_REF_SLOTS[slot]
        cx = anchor["x"] + dx * scale
        cy = anchor["y"] + dy * scale
        radius = radius_ref * scale
        inner = max(5, int(radius * SKILL_ROI_INNER))
        mask = (xx - cx) ** 2 + (yy - cy) ** 2 <= inner ** 2
        values = gray[mask].astype(np.float32)
        if values.size == 0:
            state, white_pct, p90, mean = "uncertain", 0.0, 0.0, 0.0
        else:
            white_pct = float((values > SKILL_WHITE_LEVEL).mean() * 100)
            p90 = float(np.percentile(values, 90))
            mean = float(values.mean())
            if white_pct >= SKILL_BRIGHT_MIN:
                state = "bright"
            elif white_pct <= SKILL_DARK_MAX:
                state = "dark"
            else:
                state = "uncertain"
        skills.append({
            "slot": slot,
            "clickable": state == "bright",
            "state": state,
            "white_pct": round(white_pct, 1),
            "p90": round(p90, 1),
            "mean": round(mean, 1),
            "center": {"x": int(round(float(cx))), "y": int(round(float(cy)))},
            "radius": int(round(float(radius))),
        })

    clickable = [s["slot"] for s in skills if s["state"] == "bright"]
    dimmed = [s["slot"] for s in skills if s["state"] == "dark"]
    uncertain = [s["slot"] for s in skills if s["state"] == "uncertain"]
    scale_ok = 0.6 <= scale <= 1.9
    result: dict[str, Any] = {
        "ok": True,
        "client_size": {"width": width, "height": height},
        "geometry_source": "golden_group_anchor",
        "confident": scale_ok and not uncertain,
        "skills": skills,
        "clickable_slots": clickable,
        "dimmed_slots": dimmed,
        "uncertain_slots": uncertain,
        "selected_group": anchor["selected_group"],
        "anchor": {
            "x": int(round(float(anchor["x"]))),
            "y": int(round(float(anchor["y"]))),
            "radius": round(float(anchor["radius"]), 1),
            "scale": round(float(scale), 3),
        },
    }
    if not scale_ok:
        result["message"] = (
            "The golden anchor's size is outside the expected range; the wrong "
            "UI element may have been matched. Do not press a skill - use "
            "capture_bd2 to verify the layout."
        )
    elif uncertain:
        result["message"] = (
            "At least one slot fell in the brightness margin; do not press it. "
            "Use capture_bd2 to inspect before acting."
        )
    else:
        result["message"] = (
            "States are from this frame only. Re-check before every skill press, "
            "and after any action or map change."
        )
    return result


@mcp.tool()
def get_bd2_skill_states() -> dict[str, Any]:
    """Report which field skill slots 1..5 are lit and therefore clickable.

    Call this immediately before every skill press. It captures one frame and
    measures, wholly locally, the share of near-white pixels inside each of the
    five radial skill icons: a lit icon keeps white strokes, a disabled icon is
    greyed out. The golden selected-group button anchors the layout, so the
    readout adapts to any client size; if that anchor is missing the field skill
    bar is not on screen and the call fails instead of reporting false states.
    Returns per-slot state, the clickable/dimmed/uncertain slot lists and each
    icon's centre for clicking. No screenshot is sent to the agent. Slot
    numbers are screen positions only; no skill meaning is assumed. If
    ``confident`` is false, do not press anything: capture the screen first.
    """
    import numpy as np

    hwnd, _pid = _find_game_window()
    _focus_game(hwnd)
    left, top, width, height = _client_bounds(hwnd)
    anchor = None
    rgb = None
    for attempt in range(2):
        frame = _grab_client(left, top, width, height, hwnd=hwnd)
        rgb = np.asarray(frame)
        anchor = _skill_find_anchor(rgb, width, height)
        if anchor is not None:
            break
        if attempt == 0:
            time.sleep(0.25)  # a group switch or UI animation may blink
    if anchor is None:
        return {
            "ok": False,
            "reason": "skill_bar_not_visible",
            "client_size": {"width": width, "height": height},
            "clickable_slots": [],
            "message": (
                "No golden skill-group button was found in the lower right. "
                "The field skill bar is probably not on screen (a map, menu or "
                "loading screen). Do not press any skill; use capture_bd2 to "
                "confirm the current screen."
            ),
        }
    return _skill_analyse(rgb, width, height, anchor)


# ---------------------------------------------------------------------------
# Teleport circle: is the party standing on one?
#
# SC's two rules (2026-12-07):
#   1. look at the field: is the party standing on a teleport circle?
#   2. is the F skill a "hand" icon?
#
# The F slot sits left of the radial skill bar and only exists while the party
# is on a teleport circle. The icon is a round plate holding a dark hand
# silhouette, with a small white "F" key chip just below it.
#
# Geometry is derived from the golden skill-group anchor with an offset scaled
# by CLIENT SIZE. Do not use the anchor's measured radius: on the same layout
# it drifts between 1.69 and 1.83 and drags the probe ~150 px off the icon
# (measured 2026-12-07 - the first attempt read plain ground and produced a
# false positive from a shadow).
#
# Detection uses the white "F" chip, not overall brightness. The plate is
# semi-transparent, so its brightness follows the scenery: the same icon read
# grey 199 on the ring in one frame and 114 in another, and one half of the
# plate can sit in shadow. The chip is near-white (>=225) and 23x26 px on a
# 2560x1476 client (about 0.43 R wide), and it appears/disappears with the
# icon: measured 459-464 px present, zero absent, on four frames.
# "Is it a hand" is then a *relative* test between the palm and the plate ring,
# which is immune to shadows because both sit under the same light:
#   hand icon:   r<0.15R grey 61.9 / 61.7, ring 0.25-0.5R grey 199.3 / 199.5
#   no icon:     centre 125.5, ring 116.2  (flat scenery)
# So a drop of 60+ grey levels from ring to centre means a dark palm; a bright
# glyph such as the gathering exclamation mark would not drop at all.
# ---------------------------------------------------------------------------

TELEPORT_F_REF = (-268.9, -96.8, 31.8)  # dx, dy, radius vs anchor at 1536x864
TELEPORT_F_CHIP_MIN = 0.05     # white chip area, as a fraction of the plate disc
TELEPORT_F_CHIP_MAX = 0.30
TELEPORT_F_CHIP_W_MIN = 0.25   # chip width / plate radius
TELEPORT_F_CHIP_W_MAX = 0.80
TELEPORT_F_CHIP_DIST = (1.05, 1.95)  # chip centre distance / plate radius
TELEPORT_F_CENTRE_R = 0.20     # palm sample radius / plate radius
TELEPORT_F_RING = (0.28, 0.50)  # plate ring sample band / plate radius
TELEPORT_F_DELTA_MIN = 35.0    # ring minus palm fallback when no local template is cached
TELEPORT_F_PATCH_RATIO = 0.56  # inner-plate half-size / plate radius (captures glyph without outer rim)
TELEPORT_F_SEARCH_MARGIN = 0.14  # extra half-size / plate radius to tolerate +-6 px anchor drift
TELEPORT_F_TEMPLATE_SIZE = 48  # canonical grayscale template side length (px)
TELEPORT_F_TEMPLATE_MIN = 0.78  # minimum TM_CCOEFF_NORMED score to classify an F icon
TELEPORT_F_TEMPLATE_MARGIN = 0.08  # hand must beat every other cached F-icon class by this margin
TELEPORT_PAD_GLYPH_MIN = 0.5   # % of the character ROI covered by cyan glyphs
TELEPORT_PAD_ROI = (0.34, 0.40, 0.68, 0.74)  # x0, y0, x1, y1 as fractions

_TELEPORT_F_TEMPLATE_CACHE: dict[str, tuple[float, Any]] = {}


def _teleport_f_templates() -> dict[str, Any]:
    """Load local F-slot glyph templates (`f_icon_<kind>.png`) from `.local_cache/`."""
    import cv2

    cache_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".local_cache")
    if not os.path.isdir(cache_dir):
        return {}
    out: dict[str, Any] = {}
    for fname in os.listdir(cache_dir):
        if not (fname.startswith("f_icon_") and fname.endswith(".png")):
            continue
        kind = fname[len("f_icon_"):-len(".png")].strip()
        if not kind:
            continue
        fpath = os.path.join(cache_dir, fname)
        try:
            mtime = os.path.getmtime(fpath)
        except OSError:
            continue
        cached = _TELEPORT_F_TEMPLATE_CACHE.get(kind)
        if cached is not None and cached[0] == mtime:
            out[kind] = cached[1]
            continue
        tpl = cv2.imread(fpath, cv2.IMREAD_GRAYSCALE)
        if tpl is None or tpl.size == 0:
            continue
        if tpl.shape != (TELEPORT_F_TEMPLATE_SIZE, TELEPORT_F_TEMPLATE_SIZE):
            tpl = cv2.resize(
                tpl,
                (TELEPORT_F_TEMPLATE_SIZE, TELEPORT_F_TEMPLATE_SIZE),
                interpolation=cv2.INTER_AREA,
            )
        _TELEPORT_F_TEMPLATE_CACHE[kind] = (mtime, tpl)
        out[kind] = tpl
    return out


def _teleport_f_classify(
    gray, fx: float, fy: float, radius: float, *, templates: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Classify the F-slot glyph against cached local `f_icon_*.png` templates.

    Distinguishes the teleport hand icon (`hand`) from NPC interaction icons
    that share the same white plate + dark silhouette + white `F` chip geometry
    (such as the merchant money-bag `shop` icon in Story 5, which fooled the
    ring-minus-centre brightness delta test with delta=82.3).
    """
    import cv2

    tpls = _teleport_f_templates() if templates is None else templates
    if "hand" not in tpls:
        return {"classifier": "delta_fallback", "f_kind": None, "scores": {}}

    h, w = gray.shape[:2]
    half = int(round(radius * (TELEPORT_F_PATCH_RATIO + TELEPORT_F_SEARCH_MARGIN)))
    cx, cy = int(round(fx)), int(round(fy))
    x0, y0 = max(0, cx - half), max(0, cy - half)
    x1, y1 = min(w, cx + half), min(h, cy + half)
    if x1 - x0 < 12 or y1 - y0 < 12:
        return {"classifier": "template", "f_kind": "unknown", "scores": {}, "is_hand": False}

    target_side = int(
        round(
            TELEPORT_F_TEMPLATE_SIZE
            * (TELEPORT_F_PATCH_RATIO + TELEPORT_F_SEARCH_MARGIN)
            / TELEPORT_F_PATCH_RATIO
        )
    )
    patch = cv2.resize(
        gray[y0:y1, x0:x1].astype("uint8"),
        (target_side, target_side),
        interpolation=cv2.INTER_AREA,
    )
    scores: dict[str, float] = {}
    for kind, tpl in tpls.items():
        if patch.shape[0] < tpl.shape[0] or patch.shape[1] < tpl.shape[1]:
            continue
        res = cv2.matchTemplate(patch, tpl, cv2.TM_CCOEFF_NORMED)
        scores[kind] = round(float(res.max()), 4)

    hand_score = scores.get("hand", -1.0)
    other_scores = {k: v for k, v in scores.items() if k != "hand"}
    best_other = max(other_scores.values()) if other_scores else -1.0
    best_kind = max(scores, key=lambda k: scores[k]) if scores else "unknown"
    best_score = scores.get(best_kind, -1.0)

    is_hand = (
        hand_score >= TELEPORT_F_TEMPLATE_MIN
        and (not other_scores or hand_score >= best_other + TELEPORT_F_TEMPLATE_MARGIN)
    )
    if is_hand:
        f_kind = "hand"
    elif best_kind != "hand" and best_score >= TELEPORT_F_TEMPLATE_MIN:
        f_kind = best_kind
    else:
        f_kind = "unknown"

    return {
        "classifier": "template",
        "f_kind": f_kind,
        "is_hand": bool(is_hand),
        "scores": scores,
    }


def _teleport_f_read(rgb, width: int, height: int, anchor: dict[str, Any]) -> dict[str, Any]:
    """Read the F slot: is the hand icon present?"""
    import cv2
    import numpy as np

    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    dx, dy, r_ref = TELEPORT_F_REF
    fx = anchor["x"] + dx * width / SKILL_REF_W
    fy = anchor["y"] + dy * height / SKILL_REF_H
    radius = max(10.0, r_ref * width / SKILL_REF_W)
    disc = float(np.pi * radius * radius)

    # white "F" chip below the plate, searched in a local crop only
    x0 = max(0, int(fx - 2.0 * radius))
    x1 = min(width, int(fx + 2.0 * radius))
    y0 = max(0, int(fy - 1.5 * radius))
    y1 = min(height, int(fy + 2.0 * radius))
    chip: dict[str, Any] | None = None
    if x1 - x0 > 8 and y1 - y0 > 8:
        crop = (gray[y0:y1, x0:x1] > 225).astype(np.uint8)
        count, _labels, stats, centres = cv2.connectedComponentsWithStats(crop)
        best = None
        for i in range(1, count):
            area = int(stats[i][4])
            if area < 100:
                continue
            bw, bh = int(stats[i][2]), int(stats[i][3])
            cx = float(centres[i][0] + x0)
            cy = float(centres[i][1] + y0)
            dist = float(np.hypot(cx - fx, cy - fy)) / radius
            if not (TELEPORT_F_CHIP_DIST[0] <= dist <= TELEPORT_F_CHIP_DIST[1]):
                continue
            if not (TELEPORT_F_CHIP_MIN <= area / disc <= TELEPORT_F_CHIP_MAX):
                continue
            if not (TELEPORT_F_CHIP_W_MIN * radius <= bw <= TELEPORT_F_CHIP_W_MAX * radius):
                continue
            aspect = bw / max(1, bh)
            if not (0.55 <= aspect <= 1.8):
                continue
            if best is None or area > best["area"]:
                best = {
                    "area": area, "center": {"x": int(round(cx)), "y": int(round(cy))},
                    "size": {"w": bw, "h": bh}, "distance": round(dist, 2),
                }
        chip = best

    yy, xx = np.ogrid[:height, :width]
    d = np.sqrt((xx - fx) ** 2 + (yy - fy) ** 2)
    centre = float(gray[d < TELEPORT_F_CENTRE_R * radius].mean())
    ring = float(gray[(d > TELEPORT_F_RING[0] * radius) & (d < TELEPORT_F_RING[1] * radius)].mean())
    delta = ring - centre

    present = chip is not None
    if present:
        cls = _teleport_f_classify(gray, fx, fy, radius)
        if cls["classifier"] == "template":
            is_hand = bool(cls["is_hand"])
            f_kind = cls["f_kind"]
        else:
            is_hand = bool(delta > TELEPORT_F_DELTA_MIN)
            f_kind = "hand" if is_hand else "unknown"
    else:
        cls = {"classifier": "none", "scores": {}}
        is_hand = False
        f_kind = "none"

    return {
        "present": bool(present),
        "is_hand": bool(is_hand),
        "f_kind": f_kind,
        "classifier": cls["classifier"],
        "template_scores": cls["scores"],
        "center": {"x": int(round(float(fx))), "y": int(round(float(fy)))},
        "radius": round(radius, 1),
        "chip": chip,
        "centre_gray": round(centre, 1),
        "ring_gray": round(ring, 1),
        "delta": round(delta, 1),
    }


def _teleport_pad_visual(rgb, width: int, height: int) -> dict[str, Any]:
    """Rule 1, best effort: cyan magic-circle glyphs near the party."""
    import cv2
    import numpy as np

    r = rgb[:, :, 0].astype(np.int16)
    g = rgb[:, :, 1].astype(np.int16)
    b = rgb[:, :, 2].astype(np.int16)
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    v = hsv[:, :, 2].astype(np.int16)
    s = hsv[:, :, 1].astype(np.int16)
    glyph = (b > r + 15) & (g > r + 5) & (v > 150) & (s > 40)
    x0, y0, x1, y1 = TELEPORT_PAD_ROI
    roi = np.zeros((height, width), dtype=bool)
    roi[int(height * y0):int(height * y1), int(width * x0):int(width * x1)] = True
    inside = glyph & roi
    pct = float(inside.sum() / max(1, roi.sum()) * 100)
    result: dict[str, Any] = {"found": pct >= TELEPORT_PAD_GLYPH_MIN, "glyph_pct": round(pct, 3)}
    if inside.any():
        ys, xs = np.nonzero(inside)
        result["center"] = {"x": int(xs.mean()), "y": int(ys.mean())}
        result["bbox"] = {
            "x0": int(xs.min()), "y0": int(ys.min()),
            "x1": int(xs.max()), "y1": int(ys.max()),
        }
    return result


@mcp.tool()
def get_bd2_teleport_state() -> dict[str, Any]:
    """Report whether the party is standing on a teleport circle.

    Applies SC's two rules on one captured frame, wholly locally:
      1. is there a cyan magic circle under the party (corroborating evidence);
      2. is the F skill a hand icon (the authoritative signal - the F slot only
         exists while the party stands on a usable teleport circle).
    A visible circle alone is not a vote: the plate and the F icon are both
    semi-transparent over the scenery, so one half of either can sit in shadow.
    ``on_pad`` therefore follows the hand icon (a dark palm on a round plate
    with a white "F" chip below it), and ``pad_visual`` is corroborating
    evidence only.
    Returns ``ok``, ``on_pad``, ``confident``, ``reason``, ``f_icon``,
    ``pad_visual`` and the F slot's centre. No screenshot is sent to the agent.
    If the golden skill-group anchor is missing the party is not in field mode
    and the call returns ``skill_bar_not_visible``.
    """
    import numpy as np

    hwnd, _pid = _find_game_window()
    _focus_game(hwnd)
    left, top, width, height = _client_bounds(hwnd)
    rgb = np.asarray(
        _grab_client(left, top, width, height, hwnd=hwnd)
    )
    anchor = _skill_find_anchor(rgb, width, height)
    if anchor is None:
        return {
            "ok": False,
            "reason": "skill_bar_not_visible",
            "on_pad": False,
            "client_size": {"width": width, "height": height},
            "message": (
                "No golden skill-group button was found, so the party is not in "
                "field mode (map, menu or loading screen). Capture the screen to "
                "see where you are."
            ),
        }

    f_icon = _teleport_f_read(rgb, width, height, anchor)
    pad = _teleport_pad_visual(rgb, width, height)

    if f_icon["is_hand"]:
        reason = "hand_icon"
        on_pad, confident = True, True
        message = "The F skill is a hand icon: the party is standing on a teleport circle."
    elif f_icon["present"]:
        reason = "f_icon_not_hand"
        on_pad, confident = False, False
        message = (
            "The F slot shows an icon but it is not a hand silhouette, so it is a "
            "different interaction (for example collecting from a pet). Do not "
            "assume a teleport; inspect the screen."
        )
    elif pad["found"]:
        reason = "pad_visible_but_no_hand"
        on_pad, confident = False, False
        message = (
            "A cyan circle is visible near the party but there is no F icon. Treat "
            "this as NOT on a teleport circle and inspect the screen."
        )
    else:
        reason = "no_f_icon"
        on_pad, confident = False, True
        message = "No F icon: the party is not on a teleport circle."

    return {
        "ok": True,
        "on_pad": bool(on_pad),
        "confident": bool(confident),
        "reason": reason,
        "client_size": {"width": width, "height": height},
        "f_icon": f_icon,
        "pad_visual": pad,
        "message": message,
    }


# ---------------------------------------------------------------------------
# Teleport map (移动魔法阵): opened by pressing the hand F icon while standing on
# a teleport circle. Verified live 2026-12-07 on 2560x1476:
#   - the page opens within ~1.6 s and its title reads 移动魔法阵 (top-left);
#   - the footer names the current page, e.g. 安全 卢戈镇 / 战斗Ⅰ 卢戈森林 /
#     战斗Ⅱ 卢戈森林深处 - i.e. every cassette has a safe area and two battle
#     maps, and the map pages are ordered safe -> battle I -> battle II;
#   - page arrows sit at x 0.195 and 0.805, y 0.480; the back arrow is at
#     (0.067, 0.042); page dots sit under the footer label.
# The tool only opens the map and reports the current page. It never turns a
# page and never picks a destination: those are separate, not-yet-taught steps.
# ---------------------------------------------------------------------------

TELEPORT_MAP_TITLE_REGION = (0.00, 0.00, 0.35, 0.08)   # x0, y0, x1, y1
# The footer label is centred; cropping the middle and re-reading at 2x is what
# makes the small coloured prefix (安全 / 战斗Ⅰ / 战斗Ⅱ) legible - at 1x the
# prefix is often dropped and only the place name comes back.
TELEPORT_MAP_FOOTER_REGION = (0.20, 0.86, 0.80, 0.99)


def _teleport_map_text(img, width: int, height: int, region, scale: float = 2.0) -> str:
    x0, y0, x1, y1 = region
    px0, py0 = int(width * x0), int(height * y0)
    px1, py1 = int(width * x1), int(height * y1)
    crop = img.crop((px0, py0, px1, py1))
    boxes = _cassette_ocr(crop, origin=(px0, py0), scale=scale, border=8)
    return " ".join(b["text"] for b in boxes)


def _teleport_map_kind(label: str) -> str:
    """Classify a footer label into safe / battle / unknown.

    The Roman numeral is **not** used: measured 2026-12-07, `战斗Ⅰ` OCRs as
    `战斗ⅱ` (the serif capital I looks like a small ii), so a numeral-based
    split silently relabels every battle-I page as battle-II. Use the prefix
    word, and prefer the prefix colour (see ``_teleport_map_prefix``).
    """
    text = label.replace(" ", "")
    if "安全" in text:
        return "safe"
    if "战斗" in text:
        return "battle"
    return "unknown"


def _teleport_map_prefix(img, width: int, height: int) -> dict[str, Any]:
    """Read the footer prefix (安全 / 战斗) from its colour.

    Measured on 2560x1476: `安全` is green, `战斗` is red, and the place name
    after them is white. Counting strongly saturated bright pixels by hue is
    immune to the numeral problem, so it is the primary kind signal; the OCR
    word is only the fallback.
    """
    import numpy as np

    x0, y0 = int(width * 0.28), int(height * 0.885)
    x1, y1 = int(width * 0.62), int(height * 0.945)
    crop = np.asarray(img.crop((x0, y0, x1, y1)).convert("RGB"), dtype=np.int16)
    r, g, b = crop[..., 0], crop[..., 1], crop[..., 2]
    v = crop.max(axis=2)
    sat = crop.max(axis=2) - crop.min(axis=2)
    lit = (v > 110) & (sat > 55)
    red = int(np.count_nonzero(lit & (r > g + 40) & (r > b + 40)))
    green = int(np.count_nonzero(lit & (g > r + 30) & (g > b + 30)))
    total = red + green
    if total < 40:
        colour = "unknown"
    elif red >= green * 1.4:
        colour = "red"
    elif green >= red * 1.4:
        colour = "green"
    else:
        colour = "unknown"
    return {
        "colour": colour,
        "prefix": {"red": "战斗", "green": "安全"}.get(colour, ""),
        "red_px": red,
        "green_px": green,
    }


# Page-dash row under the footer label. Measured 2026-12-07 at 2560x1476:
# 7 dashes on 剧情19 and 4 on 角色6, i.e. one dash per page of that map, all
# centred on the client width, pitch 52 px, dash ~28 px wide, strip grey 41-42,
# idle dash 55, current-page dash 217. The bright dash is therefore both the
# page index and, by counting the row, the page total - no OCR involved.
TELEPORT_MAP_DASH_BAND = (0.944, 0.958)   # y0, y1 as fractions of height


def _otsu_threshold(values, bins: int = 96) -> float:
    """Grey level that best splits a 1-D sample into two classes."""
    import numpy as np

    sample = np.asarray(values, dtype=float).ravel()
    if sample.size == 0:
        return 0.0
    low, high = float(sample.min()), float(sample.max())
    if high - low < 1e-6:
        return high
    hist, edges = np.histogram(sample, bins=bins, range=(low, high))
    hist = hist.astype(float)
    centres = (edges[:-1] + edges[1:]) / 2
    total = hist.sum()
    weight_bg = np.cumsum(hist)
    weight_fg = total - weight_bg
    sum_bg = np.cumsum(hist * centres)
    sum_total = sum_bg[-1]
    valid = (weight_bg > 0) & (weight_fg > 0)
    if not valid.any():
        return high
    mean_bg = np.divide(sum_bg, weight_bg, out=np.zeros_like(sum_bg), where=weight_bg > 0)
    mean_fg = np.divide(sum_total - sum_bg, weight_fg, out=np.zeros_like(sum_bg), where=weight_fg > 0)
    variance = weight_bg * weight_fg * (mean_bg - mean_fg) ** 2
    variance[~valid] = -1.0
    return float(centres[int(np.argmax(variance))])


def _teleport_map_dashes(img, width: int, height: int) -> dict[str, Any]:
    """Read the page-dash row under the footer label.

    The row is a line of small pills centred on the client width: one pill per
    page, the current page's pill is the bright one. Nothing about the row is a
    constant of the game - the strip behind the pills and the idle pills both
    follow the map art (measured 2026-12-07: 剧情19 strip 41 / idle pill 55,
    剧情1's town page strip 31 / idle pill 63), and the pill geometry changes
    too (剧情19: pitch 52 px, pill 28 px; 剧情1: pitch ~50 px, pill 32 px).
    So the threshold comes from the band's own median, a bright pill whose glow
    fuses it with its neighbours is split again at its internal minimum, and the
    pitch is measured from the row itself. A page count is never assumed.
    """
    import numpy as np

    y0 = int(height * TELEPORT_MAP_DASH_BAND[0])
    y1 = int(height * TELEPORT_MAP_DASH_BAND[1])
    crop = np.asarray(img.crop((0, y0, width, y1)).convert("L"), dtype=np.int16)
    cols = crop.max(axis=0).astype(float)
    background = float(np.median(cols))
    scale = height / 1476.0

    # Pills are flat-topped and sit only ~20 grey levels above the gaps between
    # them, while the current page's pill is far brighter than both, so no single
    # grey level separates them on every map (剧情19 strip 41 / idle 55, 剧情1's
    # town page gaps 37-50 / idle 56-78 / current 218). Detect them by *local
    # prominence* instead: a pill is a plateau that stands out from the darkest
    # column within one pill width on either side. That window is measured from
    # the bright pill, which is always present and always unambiguous. The window
    # must stay near one pill width: a wider one reaches past the row into the
    # dark scenery, which makes the *gaps* between pills look prominent and fuses
    # neighbouring pills into a single run.
    smooth = np.convolve(cols, np.ones(3) / 3.0, mode="same")
    peak = float(smooth.max())
    if peak <= background + 4:
        return {"count": 0, "index": 0, "peaks": [], "centres": [],
                "background": round(background, 1), "threshold": None}
    bright_x = int(np.argmax(smooth))
    half = background + 0.5 * (peak - background)
    left = bright_x
    while left > 0 and smooth[left - 1] > half:
        left -= 1
    right = bright_x
    while right < width - 1 and smooth[right + 1] > half:
        right += 1
    pill_w = max(8.0, float(right - left + 1))
    win = max(4, int(round(0.9 * pill_w)))
    padded = np.pad(smooth, win, mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, 2 * win + 1)
    prominence = smooth - windows.min(axis=1)
    candidate = (prominence >= 8.0) & (smooth >= background + 4.0)

    min_w = max(4, int(round(6 * scale)))
    plateaus: list[list[int]] = []
    start = None
    for x, flag in enumerate(candidate):
        if flag and start is None:
            start = x
        elif not flag and start is not None:
            if x - start >= min_w:
                plateaus.append([start, x - 1])
            start = None
    if start is not None and width - start >= min_w:
        plateaus.append([start, width - 1])
    if not plateaus:
        return {"count": 0, "index": 0, "peaks": [], "centres": [],
                "background": round(background, 1), "threshold": None,
                "pill_width": round(pill_w, 1)}

    centres = [(a + b) / 2 for a, b in plateaus]
    peaks = [int(cols[a:b + 1].max()) for a, b in plateaus]
    bright_pos = max(range(len(peaks)), key=lambda i: peaks[i])

    # Grow the row outwards from the bright pill and demand a consistent pitch;
    # the first accepted gap defines that pitch, measured on this very page.
    keep = {bright_pos}
    pitch: float | None = None
    for direction in (-1, 1):
        pos = bright_pos
        while True:
            nxt = pos + direction
            if not (0 <= nxt < len(centres)):
                break
            gap = abs(centres[nxt] - centres[pos])
            if pitch is None:
                if not (0.6 * pill_w <= gap <= 3.0 * pill_w):
                    break
                pitch = gap
            elif abs(gap - pitch) > 0.35 * pitch:
                break
            keep.add(nxt)
            pos = nxt

    row = sorted(keep)
    row_centres = [centres[i] for i in row]
    row_peaks = [peaks[i] for i in row]
    if len(row_centres) >= 2:
        mid = (row_centres[0] + row_centres[-1]) / 2
        if abs(mid - width / 2) > 3 * (pitch or 52 * scale):
            return {"count": 0, "index": 0, "peaks": [], "centres": [],
                    "background": round(background, 1), "threshold": None,
                    "pill_width": round(pill_w, 1), "rejected": "not_centred"}
    top = max(row_peaks)
    bright = [i + 1 for i, p in enumerate(row_peaks) if p >= top - 8]
    return {
        "count": len(row),
        "index": bright[0] if len(bright) == 1 else 0,
        "peaks": row_peaks,
        "centres": [int(round(c)) for c in row_centres],
        "pitch": round(pitch, 1) if pitch else None,
        "background": round(background, 1),
        "pill_width": round(pill_w, 1),
    }


# Destination markers on a map page. Measured 2026-12-07 at 2560x1476: a white
# ring (r ~40) with a small amber pointer above it and a near-white rounded chip
# carrying the number ~54 px (1.35 R) below the ring centre. Both the safe page
# and the battle pages use the same geometry; only the ring's surroundings differ.
TELEPORT_MARKER_RING_OFFSET = 54.0     # chip centre is this far below ring centre
TELEPORT_MARKER_ANNULUS = (26.0, 52.0)  # ring band, relative to the ring centre


def _teleport_map_markers(
    img, width: int, height: int, *, with_numbers: bool = True
) -> list[dict[str, Any]]:
    """Locate the numbered destination markers on the open map page.

    Pure pixels: near-white mask -> compact chip-sized blobs -> require white
    ring evidence in the annulus 54 px above each chip. The number is read from
    the chip crop at 4x, so the marker list carries both a clickable centre and
    the number the player sees.
    """
    import numpy as np

    array = np.asarray(img.convert("RGB"), dtype=np.int16)
    v = array.max(axis=2)
    sat = array.max(axis=2) - array.min(axis=2)
    white = (v >= 235) & (sat <= 32)

    body = np.zeros((height, width), dtype=bool)
    body[int(height * 0.10):int(height * 0.84), int(width * 0.22):int(width * 0.78)] = True
    white &= body

    scale = height / 1476.0
    off = int(round(TELEPORT_MARKER_RING_OFFSET * scale))
    r0, r1 = (int(round(TELEPORT_MARKER_ANNULUS[0] * scale)),
              int(round(TELEPORT_MARKER_ANNULUS[1] * scale)))

    chips = _blobs(white, 150)
    chips = [c for c in chips
             if 14 <= c["w"] <= 34 and 18 <= c["h"] <= 38 and c["area"] >= 180]

    markers = []
    for chip in chips:
        cy = chip["cy"] - off
        cx = chip["cx"]
        if cy - r1 < 0 or cy + r1 >= height:
            continue
        y0, y1 = cy - r1, cy + r1 + 1
        x0, x1 = max(0, cx - r1), min(width, cx + r1 + 1)
        sub = white[y0:y1, x0:x1]
        yy, xx = np.mgrid[0:sub.shape[0], 0:sub.shape[1]]
        rr = np.hypot(yy - (cy - y0), xx - (cx - x0))
        band = sub & (rr >= r0) & (rr <= r1)
        ring_px = int(np.count_nonzero(band))
        if ring_px < int(250 * scale * scale):
            continue
        # A real marker is a full ring, so all four quadrants carry white. A text
        # label above a chip only lights one or two (measured 0/72/3/241 on a
        # false candidate vs 266/221/357/335 on the real ring).
        half_h, half_w = band.shape[0] // 2, band.shape[1] // 2
        quadrants = [
            int(np.count_nonzero(band[:half_h, :half_w])),
            int(np.count_nonzero(band[:half_h, half_w:])),
            int(np.count_nonzero(band[half_h:, :half_w])),
            int(np.count_nonzero(band[half_h:, half_w:])),
        ]
        if sum(1 for q in quadrants if q >= int(40 * scale * scale)) < 4:
            continue
        markers.append({
            "ring_center": {"x": int(cx), "y": int(cy)},
            "chip_center": {"x": int(chip["cx"]), "y": int(chip["cy"])},
            "ring_px": ring_px,
            "ring_quadrants": quadrants,
            "number": None,
        })

    if with_numbers:
        for marker in markers:
            marker["number"] = _teleport_marker_number(img, marker["chip_center"])
    markers.sort(key=lambda m: -m["ring_px"])
    deduped: list[dict[str, Any]] = []
    for marker in markers:
        cx, cy = marker["ring_center"]["x"], marker["ring_center"]["y"]
        if any(abs(cx - d["ring_center"]["x"]) < int(40 * scale)
               and abs(cy - d["ring_center"]["y"]) < int(40 * scale) for d in deduped):
            continue
        deduped.append(marker)
    markers = deduped
    markers.sort(key=lambda m: m["ring_center"]["x"])
    for position, marker in enumerate(markers, start=1):
        marker["order"] = position
    return markers


def _teleport_marker_number(img, center: dict[str, int]) -> int | None:
    """Read the digit on a marker chip. The chip is only ~19x26 px, so this is
    best-effort: callers must fall back to the left-to-right ``order``."""
    cx, cy = center["x"], center["y"]
    crop = img.crop((cx - 16, cy - 18, cx + 16, cy + 20))
    boxes = _cassette_ocr(crop, origin=(cx - 16, cy - 18), scale=3.0, border=8)
    for box in boxes:
        if box["score"] < 0.5:
            continue
        digits = "".join(ch for ch in box["text"] if ch.isascii() and ch.isdigit())
        if digits:
            return int(digits)
    return None


def _blobs(mask, min_area: int = 100) -> list[dict[str, Any]]:
    """Connected components of a boolean mask (8-connected)."""
    import numpy as np

    height, width = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    out: list[dict[str, Any]] = []
    for y in range(height):
        for x in np.nonzero(mask[y] & ~seen[y])[0]:
            if seen[y, x]:
                continue
            stack = [(y, x)]
            seen[y, x] = True
            pts = []
            while stack:
                cy, cx = stack.pop()
                pts.append((cy, cx))
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        ny, nx = cy + dy, cx + dx
                        if 0 <= ny < height and 0 <= nx < width and mask[ny, nx] and not seen[ny, nx]:
                            seen[ny, nx] = True
                            stack.append((ny, nx))
            if len(pts) < min_area:
                continue
            ys = [p[0] for p in pts]
            xs = [p[1] for p in pts]
            out.append({
                "area": len(pts),
                "x0": min(xs), "x1": max(xs), "y0": min(ys), "y1": max(ys),
                "cx": sum(xs) // len(xs), "cy": sum(ys) // len(ys),
                "w": max(xs) - min(xs) + 1, "h": max(ys) - min(ys) + 1,
            })
    return out


def _teleport_map_state(img, width: int, height: int, with_markers: bool = True) -> dict[str, Any]:
    """Read the footer page model (label / kind / index / count) in one frame."""
    label = _teleport_map_text(img, width, height, TELEPORT_MAP_FOOTER_REGION)
    prefix = _teleport_map_prefix(img, width, height)
    dashes = _teleport_map_dashes(img, width, height)
    kind = {"red": "battle", "green": "safe"}.get(prefix["colour"], _teleport_map_kind(label))
    state = {
        "page_label": label,
        "page_kind": kind,
        "prefix": prefix["prefix"],
        "page_index": dashes["index"],
        "page_count": dashes["count"],
    }
    if with_markers:
        state["markers"] = _teleport_map_markers(img, width, height)
    return state


@mcp.tool()
def open_teleport_map_bd2(timeout: float = 12.0) -> dict[str, Any]:
    """Open the 移动魔法阵 teleport map from a teleport circle.

    Requires the party to be standing on a teleport circle (the F skill shows a
    hand icon). It clicks that F icon once, waits for the map title, and reports
    the current page from the footer label. It does **not** turn pages and does
    **not** choose a destination - stop here unless a further step is taught.

    Returns ``ok``, ``reason`` (``teleport_map_open`` / ``not_on_teleport_circle``
    / ``map_not_opened`` / ``skill_bar_not_visible`` / ``window_unavailable``),
    ``page_label``, ``page_kind`` (``safe`` / ``battle`` / ``unknown``),
    ``page_index`` and ``page_count`` (read from the pill row under the footer,
    so the total page count is exact and no Roman numeral has to be OCR'd; the
    row is measured per page - its pill width, pitch and brightness all follow
    the map art), ``prefix``, ``title``
    and the F icon's ``center``. A timeout of 3-30 s is clamped; one click only,
    never retried.
    """
    import numpy as np

    try:
        hwnd, _pid = _find_game_window()
    except GameWindowNotFound as exc:
        return {"ok": False, "reason": "window_unavailable", "message": str(exc)}
    _focus_game(hwnd)
    left, top, width, height = _client_bounds(hwnd)
    deadline = time.monotonic() + max(3.0, min(30.0, float(timeout)))

    img = _grab_client(left, top, width, height, hwnd=hwnd)
    anchor = _skill_find_anchor(np.asarray(img), width, height)
    if anchor is None:
        return {
            "ok": False,
            "reason": "skill_bar_not_visible",
            "message": (
                "No golden skill-group button found: the party is not in field "
                "mode. Capture the screen to see where you are."
            ),
        }
    f_icon = _teleport_f_read(np.asarray(img), width, height, anchor)
    if not f_icon["is_hand"]:
        return {
            "ok": False,
            "reason": "not_on_teleport_circle",
            "f_icon": f_icon,
            "message": (
                "The F skill is not a hand icon, so the party is not on a teleport "
                "circle. Walk onto one first; do not click F blindly."
            ),
        }

    cx, cy = f_icon["center"]["x"], f_icon["center"]["y"]
    win_input.click(left + cx, top + cy)

    last_title = ""
    fallback_at = time.monotonic() + 2.2
    used_key_fallback = False
    while time.monotonic() < deadline:
        time.sleep(0.35)
        img = _grab_client(left, top, width, height, hwnd=hwnd)
        last_title = _teleport_map_text(img, width, height, TELEPORT_MAP_TITLE_REGION)
        if "移动魔法阵" in last_title:
            state = _teleport_map_state(img, width, height, with_markers=True)
            state.update({
                "ok": True,
                "reason": "teleport_map_open",
                "opened_by": "key_f_fallback" if used_key_fallback else "click",
                "title": last_title,
                "f_icon_center": {"x": cx, "y": cy},
                "client_size": {"width": width, "height": height},
                "message": (
                    "Teleport map is open. Only opening is authorised: do not turn "
                    "pages or pick a destination unless told to."
                ),
            })
            return state
        if not used_key_fallback and time.monotonic() >= fallback_at:
            # Clicking the F plate can occasionally miss or be swallowed on some
            # frames (observed 2026-12-29 on 剧情1); pressing keyboard 'f' once
            # while still confirmed on the pad opens 移动魔法阵 reliably.
            used_key_fallback = True
            win_input.press_key("f")
    return {
        "ok": False,
        "reason": "map_not_opened",
        "title": last_title,
        "f_icon_center": {"x": cx, "y": cy},
        "message": (
            "The F icon was clicked once but the teleport map title did not appear "
            "within the timeout. Capture the screen; do not click again blindly."
        ),
    }


# The safe-page markers do not travel directly: they open a `生成魔法阵` modal
# ("go to the selected magic circle? the previous one will disappear") whose
# confirm button sits in the button row. Measured 2026-12-07: 取消 at x 0.439,
# 生成 at x 0.562, both at y 0.593 of the client area.
TELEPORT_CONFIRM_BAND = (0.35, 0.55, 0.65, 0.63)   # x0, y0, x1, y1


def _teleport_confirm_dialog(img, width: int, height: int) -> bool:
    x0, y0, x1, y1 = TELEPORT_CONFIRM_BAND
    px0, py0 = int(width * x0), int(height * y0)
    px1, py1 = int(width * x1), int(height * y1)
    crop = img.crop((px0, py0, px1, py1))
    boxes = _cassette_ocr(crop, origin=(px0, py0), scale=2.0, border=8)
    text = "".join(b["text"] for b in boxes)
    return "生成" in text or "取消" in text


def _teleport_click_confirm(img, width: int, height: int) -> dict[str, Any] | None:
    """Click 生成 on the `生成魔法阵` modal; returns the click point."""
    x0, y0, x1, y1 = TELEPORT_CONFIRM_BAND
    px0, py0 = int(width * x0), int(height * y0)
    px1, py1 = int(width * x1), int(height * y1)
    crop = img.crop((px0, py0, px1, py1))
    boxes = _cassette_ocr(crop, origin=(px0, py0), scale=2.0, border=8)
    for box in boxes:
        if "生成" in box["text"]:
            return {"x": int(box["cx"]), "y": int(box["cy"])}
    return None


@mcp.tool()
def cast_teleport_skill_bd2(slot: int = 5, timeout: float = 12.0) -> dict[str, Any]:
    """Open the 移动魔法阵 map from anywhere with the teleport skill (skill 5).

    This is the taught fallback for "not on a teleport circle and none visible in
    the field": skill group 2's slot 5 is the teleport skill. It is clicked once
    (mouse, not a key), and the map opens on the **leftmost safe page** rather
    than the page the party is on - that is what makes it the way back when the
    party is lost.

    Returns ``ok``, ``reason`` (``teleport_map_open`` / ``skill_not_available`` /
    ``skill_bar_not_visible`` / ``map_not_opened`` / ``window_unavailable``),
    the page model (``page_label`` / ``page_kind`` / ``page_index`` /
    ``page_count``) and ``markers`` (see ``teleport_map_go_bd2``). One click only,
    never retried: a skill press is not free.
    """
    import numpy as np

    try:
        hwnd, _pid = _find_game_window()
    except GameWindowNotFound as exc:
        return {"ok": False, "reason": "window_unavailable", "message": str(exc)}
    _focus_game(hwnd)
    left, top, width, height = _client_bounds(hwnd)
    deadline = time.monotonic() + max(3.0, min(30.0, float(timeout)))

    img = _grab_client(left, top, width, height, hwnd=hwnd)
    anchor = _skill_find_anchor(np.asarray(img), width, height)
    if anchor is None:
        return {
            "ok": False,
            "reason": "skill_bar_not_visible",
            "message": "No golden skill-group button: the party is not in field mode.",
        }
    skills = _skill_analyse(np.asarray(img), width, height, anchor)
    target = next((s for s in skills["skills"] if s["slot"] == slot), None)
    if target is None or not target["clickable"]:
        return {
            "ok": False,
            "reason": "skill_not_available",
            "slot": slot,
            "skills": skills["skills"],
            "message": (
                f"Skill slot {slot} is not clickable on this frame. Do not press a "
                "dimmed skill; inspect the skill bar first."
            ),
        }

    cx, cy = target["center"]["x"], target["center"]["y"]
    win_input.click(left + cx, top + cy)

    last_title = ""
    while time.monotonic() < deadline:
        time.sleep(0.35)
        img = _grab_client(left, top, width, height, hwnd=hwnd)
        last_title = _teleport_map_text(img, width, height, TELEPORT_MAP_TITLE_REGION)
        if "移动魔法阵" in last_title:
            state = _teleport_map_state(img, width, height, with_markers=True)
            state.update({
                "ok": True,
                "reason": "teleport_map_open",
                "title": last_title,
                "opened_by": "skill",
                "skill_center": {"x": cx, "y": cy},
                "client_size": {"width": width, "height": height},
                "message": (
                    "Map opened with the teleport skill and sits on the leftmost "
                    "safe page. Pick a destination marker to travel."
                ),
            })
            return state
    return {
        "ok": False,
        "reason": "map_not_opened",
        "title": last_title,
        "skill_center": {"x": cx, "y": cy},
        "message": (
            "The teleport skill was clicked once but the map title did not appear. "
            "Capture the screen; do not click the skill again blindly."
        ),
    }


@mcp.tool()
def teleport_map_go_bd2(
    index: int | None = None,
    number: int | None = None,
    timeout: float = 18.0,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Travel to one destination marker on the currently open 移动魔法阵 page.

    Clicks the marker's ring centre once. A battle page travels immediately; the
    safe page opens the `生成魔法阵` modal, which this tool confirms once by
    clicking `生成` (the previously generated circle disappears - that is the
    taught behaviour, not a warning to stop at).

    ``index`` is the marker's 1-based left-to-right position on the page and is
    the reliable selector; ``number`` matches the digit printed under the ring and
    is best-effort (the chip is ~19x26 px, so OCR sometimes fails). With neither,
    the tool only acts when the page has exactly one marker. ``dry_run=True``
    reports the marker without clicking. Arrival is confirmed from the field:
    ``on_pad`` reports whether the party landed on a teleport circle, read only
    after the loading fade has cleared.

    The marker under the party's own position is **not drawn** - it is replaced
    by the party icon - so a page that offered two markers offers one after you
    arrive on one of them (verified on 剧情1 page 2: two markers before the
    travel, one after). That is why ``marker_not_found`` is a normal answer when
    the requested index no longer exists.
    """
    import numpy as np

    try:
        hwnd, _pid = _find_game_window()
    except GameWindowNotFound as exc:
        return {"ok": False, "reason": "window_unavailable", "message": str(exc)}
    _focus_game(hwnd)
    left, top, width, height = _client_bounds(hwnd)
    deadline = time.monotonic() + max(5.0, min(40.0, float(timeout)))

    img = _grab_client(left, top, width, height, hwnd=hwnd)
    title = _teleport_map_text(img, width, height, TELEPORT_MAP_TITLE_REGION)
    if "移动魔法阵" not in title:
        return {
            "ok": False,
            "reason": "map_not_open",
            "title": title,
            "message": "No 移动魔法阵 title: open the map first (F icon or skill 5).",
        }

    markers = _teleport_map_markers(img, width, height)
    if not markers:
        return {
            "ok": False,
            "reason": "no_marker",
            "markers": [],
            "message": (
                "No numbered destination marker found on this page. Capture the "
                "screen; do not click blind coordinates."
            ),
        }
    if index is not None:
        chosen = next((m for m in markers if m["order"] == index), None)
        if chosen is None:
            return {
                "ok": False,
                "reason": "marker_not_found",
                "index": index,
                "markers": markers,
                "message": "That position is not on this page.",
            }
    elif number is not None:
        chosen = next((m for m in markers if m["number"] == number), None)
        if chosen is None:
            return {
                "ok": False,
                "reason": "marker_not_found",
                "number": number,
                "markers": markers,
                "message": "No marker carries that number here; use index instead.",
            }
    elif len(markers) > 1:
        return {
            "ok": False,
            "reason": "ambiguous_marker",
            "markers": markers,
            "message": "Several markers on this page: pass index (1-based, left to right).",
        }
    else:
        chosen = markers[0]

    point = chosen["ring_center"]
    state = _teleport_map_state(img, width, height, with_markers=False)
    if dry_run:
        return {
            "ok": True,
            "reason": "dry_run",
            "marker": chosen,
            "click_point": point,
            "page": state,
            "client_size": {"width": width, "height": height},
        }

    win_input.click(left + point["x"], top + point["y"])

    confirmed_dialog = False
    while time.monotonic() < deadline:
        time.sleep(0.4)
        img = _grab_client(left, top, width, height, hwnd=hwnd)
        if not confirmed_dialog and _teleport_confirm_dialog(img, width, height):
            target = _teleport_click_confirm(img, width, height)
            if target is None:
                return {
                    "ok": False,
                    "reason": "confirm_button_unreadable",
                    "marker": chosen,
                    "message": (
                        "The 生成魔法阵 modal is up but its 生成 button could not be "
                        "read. Capture the screen; do not click blindly."
                    ),
                }
            win_input.click(left + target["x"], top + target["y"])
            confirmed_dialog = True
            continue
        anchor = _skill_find_anchor(np.asarray(img), width, height)
        if anchor is not None:
            # The loading fade passes through frames that are almost black, and
            # the anchor test can fire on one of them: a travel was reported as
            # "arrived, on_pad false" while the frame was still fading (measured
            # centre grey 1.8 / ring 1.5). Demand a lit frame and a second
            # agreeing read before calling it an arrival.
            if float(np.percentile(np.asarray(img.convert("L")), 95)) < 40.0:
                continue
            time.sleep(0.45)
            settled = _grab_client(left, top, width, height, hwnd=hwnd)
            if float(np.percentile(np.asarray(settled.convert("L")), 95)) < 40.0:
                continue
            anchor = _skill_find_anchor(np.asarray(settled), width, height)
            if anchor is None:
                continue
            f_icon = _teleport_f_read(np.asarray(settled), width, height, anchor)
            return {
                "ok": True,
                "reason": "travelled",
                "marker": chosen,
                "generated_circle": confirmed_dialog,
                "on_pad": bool(f_icon["is_hand"]),
                "f_icon": f_icon,
                "client_size": {"width": width, "height": height},
                "message": (
                    "Arrived. The party lands on the destination's teleport circle; "
                    "re-read the state before the next move."
                ),
            }
    return {
        "ok": False,
        "reason": "arrival_not_confirmed",
        "marker": chosen,
        "generated_circle": confirmed_dialog,
        "message": (
            "The marker was clicked once (and the modal confirmed if it appeared), "
            "but the field did not come back in time. Capture the screen; do not "
            "click the marker again."
        ),
    }


@mcp.tool()
def walk_onto_teleport_circle_bd2(
    keys: list[str] | None = None,
    seconds: float = 0.45,
    max_steps: int = 6,
    settle: float = 0.5,
) -> dict[str, Any]:
    """Take small WASD steps until the party stands on a teleport circle.

    The taught rule for "not on a circle but one is visible in the field" is to
    walk a couple of steps onto it. Each step is short (default 0.45 s) and the F
    slot is re-read after it, because one step on or off changes the answer. Use
    the direction that actually points at the circle on screen: ``["w"]`` up,
    ``["s"]`` down, ``["a"]`` left, ``["d"]`` right, and combine two keys for a
    diagonal.

    Returns ``ok``, ``reason`` (``on_pad`` / ``not_reached`` / ``window_unavailable``
    / ``not_in_field``), ``steps`` and ``history`` with the per-step F-icon read.
    """
    keys = keys or ["w"]
    try:
        hwnd, _pid = _find_game_window()
    except GameWindowNotFound as exc:
        return {"ok": False, "reason": "window_unavailable", "message": str(exc)}
    _focus_game(hwnd)

    history: list[dict[str, Any]] = []
    for step in range(1, max(1, int(max_steps)) + 1):
        state = get_bd2_teleport_state()
        if not state.get("ok"):
            return {
                "ok": False,
                "reason": "not_in_field" if state.get("reason") == "skill_bar_not_visible" else state.get("reason"),
                "steps": step - 1,
                "history": history,
                "message": state.get("message", ""),
            }
        if state["on_pad"]:
            return {
                "ok": True,
                "reason": "on_pad",
                "steps": step - 1,
                "history": history,
                "f_icon": state["f_icon"],
                "message": "The party is on a teleport circle.",
            }
        hold_keys_bd2(keys, max(0.04, min(2.0, float(seconds))))
        time.sleep(max(0.0, float(settle)))
        after = get_bd2_teleport_state()
        history.append({
            "step": step,
            "keys": keys,
            "on_pad": after.get("on_pad"),
            "reason": after.get("reason"),
        })
        if after.get("on_pad"):
            return {
                "ok": True,
                "reason": "on_pad",
                "steps": step,
                "history": history,
                "f_icon": after.get("f_icon"),
                "message": "Walked onto the teleport circle.",
            }
    return {
        "ok": False,
        "reason": "not_reached",
        "steps": len(history),
        "history": history,
        "message": (
            "Still not on a circle after the allowed steps. If no circle is visible "
            "in the field, use cast_teleport_skill_bd2 instead of walking further."
        ),
    }


# ---------------------------------------------------------------------------
# Field collection run (跑图收菜), taught by SC 2026-12-07
#
# Scope: story cassettes 1-5 / 7-13 / 15-17 / 19 and character cassettes 2/4/6.
# Each cassette is collected on three maps: the safe town, battle I and battle
# II - pages 1, 2 and 3 of that cassette's teleport map (SC: page 1 is the
# leftmost page and always the safe town).
#
# Skill group 2 holds the collection skills: slot 1 探查 (search, a timed buff
# that prints its remaining seconds on the icon), slot 2 吸收 (absorb, on all
# three maps), slot 3 召集 (summon) and slot 4 制服 (subdue) - the last two
# only exist on battle maps. Absorb requires search to be running. Every skill
# is used **once per map**: after the press its icon goes dark, which is the
# confirmation used here (measured 2026-12-07: 吸收/召集/制服 all went from
# white_pct 20.7/37.1/20.9 to 0.0 after one press).
#
# Flow: stand on the safe town's circle -> search + absorb in town -> travel to
# battle I -> absorb, summon, subdue -> travel to battle II -> same -> travel
# back to the safe town.
#
# "Am I on the safe town's circle" is read from the map itself: the marker under
# the party is not drawn, so an empty marker list on the town page means the
# party stands on the town's circle. 剧情2 page 1 showed one ring marker while
# the party was in 战斗Ⅰ and none after arriving back in town.
# ---------------------------------------------------------------------------

COLLECT_GROUP = 2
COLLECT_SLOT_SEARCH = 1
COLLECT_SLOT_ABSORB = 2
COLLECT_SLOT_SUMMON = 3
COLLECT_SLOT_SUBDUE = 4
COLLECT_SLOT_TELEPORT = 5
# Measured 2026-12-07 on 剧情5: the slot-1 centroid that _skill_analyse reports
# sits ~33 px above the icon's real centre, so a press there never registers.
# The magnifier's white pixels are not centred in the icon. The real centre is
# at this fraction of the client area (stable across client sizes: the bar
# scales proportionally).
COLLECT_SLOT1_CLICK_RATIO = (0.8203, 0.9485)
# The three group buttons sit on this row; the golden anchor's y is ~60 px high,
# which is why clicking at anchor.y overshoots onto the neighbouring button.
COLLECT_GROUP_BTN_RATIO = (0.916, 0.9485)
COLLECT_SEARCH_MIN_SECONDS = 20   # re-cast 探查 when less than this is left
COLLECT_MAP_ARROW_LEFT = (0.195, 0.480)
COLLECT_MAP_ARROW_RIGHT = (0.805, 0.480)
COLLECT_MAP_BACK = (0.067, 0.042)
COLLECT_TURN_LIMIT = 8
COLLECT_SEARCH_OCR_SCALE = 3.0
COLLECT_NON_TOWN_KEYWORDS = ("旅馆", "酒馆", "宿屋", "客栈")

# Region map (opened by clicking the upper-left round minimap or pressing M).
REGION_MAP_MINIMAP_RATIO = (0.150, 0.240)
REGION_MAP_BACK_RATIO = (0.088, 0.032)
REGION_MAP_TELEPORT_MIN = 0.72
_REGION_MAP_TELEPORT_CACHE: tuple[float, Any] | None = None


def _region_map_is_open(rgb, width: int, height: int) -> bool:
    """2 ms pure-pixel check: is the M region map currently open?

    Verified 2026-12-29 on 2560x1440 (战斗Ⅰ 洞穴神殿) and 2000x1100 (战斗 蜥蜴人祭坛):
    the bottom-right `世界地图` pill is bright warm cream (mean ~187-195) while
    the right-hand map canvas behind it is dark (mean < 55).
    """
    import numpy as np

    wm = rgb[int(height * 0.915):int(height * 0.955), int(width * 0.825):int(width * 0.925)]
    if wm.size == 0:
        return False
    wm_mean = float(wm.mean())
    if wm_mean < 160.0:
        return False
    r_m, g_m, b_m = float(wm[:, :, 0].mean()), float(wm[:, :, 1].mean()), float(wm[:, :, 2].mean())
    if abs(r_m - b_m) > 35.0:
        return False
    canvas = rgb[int(height * 0.25):int(height * 0.60), int(width * 0.58):int(width * 0.85)]
    if canvas.size == 0 or float(canvas.mean()) > 65.0:
        return False
    return True


def _region_map_classify(rgb, width: int, height: int) -> dict[str, Any]:
    """2 ms pure-pixel classifier for the open M region map (zero OCR).

    Distinguishes:
      * ``safe`` (green top-left prefix)
      * ``battle`` + ``is_hunting=False`` (normal 战斗Ⅰ / 战斗Ⅱ: wider red prefix,
        bottom-left bar shows grey chest + percentage, 0% mid-bar saturation)
      * ``battle`` + ``is_hunting=True`` (狩猎地图: narrower red prefix without
        Roman numeral AND bottom-left capsule shows colorful material icons,
        measured 11.10% mid-bar saturation vs 0.00% on normal battle maps).
    """
    import cv2
    import numpy as np

    roi = rgb[int(height * 0.015):int(height * 0.055), int(width * 0.115):int(width * 0.21)]
    r = roi[:, :, 0].astype(np.int16)
    g = roi[:, :, 1].astype(np.int16)
    b = roi[:, :, 2].astype(np.int16)
    red = (r > 160) & (r > g + 45) & (r > b + 45)
    green = (g > 130) & (g > r + 25) & (g > b + 20)
    red_px = int(np.count_nonzero(red))
    green_px = int(np.count_nonzero(green))

    if green_px >= 30 and green_px >= red_px * 1.4:
        return {
            "kind": "safe",
            "is_hunting": False,
            "red_px": red_px,
            "green_px": green_px,
            "red_span": 0.0,
            "mid_sat_pct": 0.0,
        }
    if red_px >= 30 and red_px >= green_px * 1.4:
        xs = np.where(red.any(axis=0))[0]
        red_span = float((xs.max() - xs.min()) / max(1, width)) if len(xs) else 0.0
        mid_bar = rgb[
            int(height * 0.895):int(height * 0.955),
            int(width * 0.16):int(width * 0.28),
        ]
        hsv = cv2.cvtColor(mid_bar, cv2.COLOR_RGB2HSV)
        mid_sat_pct = float(((hsv[:, :, 1] > 85) & (hsv[:, :, 2] > 100)).mean() * 100.0)
        is_hunting = bool(mid_sat_pct >= 2.0)
        return {
            "kind": "battle",
            "is_hunting": is_hunting,
            "red_px": red_px,
            "green_px": green_px,
            "red_span": round(red_span, 4),
            "mid_sat_pct": round(mid_sat_pct, 2),
        }
    return {
        "kind": "unknown",
        "is_hunting": False,
        "red_px": red_px,
        "green_px": green_px,
        "red_span": 0.0,
        "mid_sat_pct": 0.0,
    }


def _region_map_teleport_template():
    """Load the cached M-map teleport-circle template from `.local_cache/`."""
    global _REGION_MAP_TELEPORT_CACHE
    import cv2

    fpath = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        ".local_cache",
        "region_map_teleport_icon.png",
    )
    if not os.path.isfile(fpath):
        return None
    try:
        mtime = os.path.getmtime(fpath)
    except OSError:
        return None
    if _REGION_MAP_TELEPORT_CACHE is not None and _REGION_MAP_TELEPORT_CACHE[0] == mtime:
        return _REGION_MAP_TELEPORT_CACHE[1]
    tpl = cv2.imread(fpath, cv2.IMREAD_GRAYSCALE)
    if tpl is None or tpl.size == 0:
        return None
    _REGION_MAP_TELEPORT_CACHE = (mtime, tpl)
    return tpl


def _region_map_find_teleport_icons(
    rgb, width: int, height: int, *, template=None
) -> list[dict[str, Any]]:
    """Locate clickable teleport-circle icons on the open M region map (~5 ms)."""
    import cv2
    import numpy as np

    tpl = _region_map_teleport_template() if template is None else template
    if tpl is None:
        return []
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    scale = height / 1440.0
    tw = max(16, int(round(64 * scale)))
    tpl_s = cv2.resize(tpl, (tw, tw), interpolation=cv2.INTER_AREA)
    x0, y0 = int(width * 0.10), int(height * 0.12)
    x1, y1 = int(width * 0.62), int(height * 0.85)
    sub = gray[y0:y1, x0:x1]
    if sub.shape[0] < tw or sub.shape[1] < tw:
        return []
    res = cv2.matchTemplate(sub, tpl_s, cv2.TM_CCOEFF_NORMED)
    ys, xs = np.where(res >= REGION_MAP_TELEPORT_MIN)
    hits: list[dict[str, Any]] = []
    for y, x in sorted(zip(ys, xs), key=lambda pt: -res[pt[0], pt[1]]):
        mx = x0 + int(x) + tw // 2
        my = y0 + int(y) + tw // 2
        if any(abs(mx - h["x"]) < tw * 0.6 and abs(my - h["y"]) < tw * 0.6 for h in hits):
            continue
        hits.append({"x": mx, "y": my, "score": round(float(res[y, x]), 4)})
    return hits


def _collect_open_region_map(ctx: dict[str, Any], timeout: float = 2.5) -> dict[str, Any]:
    """Click the upper-left round minimap and wait (80 ms poll) for the M map."""
    img, rgb = _collect_grab(ctx)
    if _region_map_is_open(rgb, ctx["width"], ctx["height"]):
        return {"ok": True, "already_open": True, "rgb": rgb}
    win_input.click(
        ctx["left"] + int(ctx["width"] * REGION_MAP_MINIMAP_RATIO[0]),
        ctx["top"] + int(ctx["height"] * REGION_MAP_MINIMAP_RATIO[1]),
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.08)
        _img, rgb = _collect_grab(ctx)
        if _region_map_is_open(rgb, ctx["width"], ctx["height"]):
            return {"ok": True, "already_open": False, "rgb": rgb}
    return {"ok": False, "reason": "region_map_not_opened"}


def _collect_close_region_map(ctx: dict[str, Any], timeout: float = 2.5) -> dict[str, Any]:
    """Close the M region map via its upper-left back arrow and wait for field."""
    win_input.click(
        ctx["left"] + int(ctx["width"] * REGION_MAP_BACK_RATIO[0]),
        ctx["top"] + int(ctx["height"] * REGION_MAP_BACK_RATIO[1]),
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.08)
        _img, rgb = _collect_grab(ctx)
        if not _region_map_is_open(rgb, ctx["width"], ctx["height"]) and (
            _skill_find_anchor(rgb, ctx["width"], ctx["height"]) is not None
        ):
            return {"ok": True}
    return {"ok": False, "reason": "region_map_not_closed"}


def _collect_autowalk_via_region_map(
    ctx: dict[str, Any], icon: dict[str, Any], deadline: float
) -> dict[str, Any]:
    """Click a teleport-circle icon on the open M map and wait to arrive on pad.

    Immediately stops and reports ``combat_triggered`` if the field skill bar
    disappears continuously for >= 1.2 s during auto-walking.
    """
    import numpy as np

    win_input.click(ctx["left"] + icon["x"], ctx["top"] + icon["y"])
    # Wait up to 2.5 s for the M map to close automatically after clicking the icon.
    close_deadline = min(deadline, time.monotonic() + 2.5)
    map_closed = False
    while time.monotonic() < close_deadline:
        time.sleep(0.08)
        _img, rgb = _collect_grab(ctx)
        if not _region_map_is_open(rgb, ctx["width"], ctx["height"]):
            map_closed = True
            break
    if not map_closed:
        _collect_close_region_map(ctx, timeout=1.5)

    walk_deadline = min(deadline, time.monotonic() + 18.0)
    bar_missing_since: float | None = None
    last_center = None
    still_since: float | None = None
    while time.monotonic() < walk_deadline:
        time.sleep(0.12)
        _img, rgb = _collect_grab(ctx)
        anchor = _skill_find_anchor(rgb, ctx["width"], ctx["height"])
        if anchor is None:
            if not _region_map_is_open(rgb, ctx["width"], ctx["height"]):
                if bar_missing_since is None:
                    bar_missing_since = time.monotonic()
                elif time.monotonic() - bar_missing_since >= 1.2:
                    return {
                        "ok": False,
                        "reason": "combat_triggered",
                        "message": (
                            "Field skill bar disappeared while auto-walking to the "
                            "teleport circle (combat triggered); stopping."
                        ),
                    }
            continue
        bar_missing_since = None
        f_icon = _teleport_f_read(rgb, ctx["width"], ctx["height"], anchor)
        if f_icon["is_hand"]:
            return {"ok": True, "reason": "arrived_on_pad", "f_icon": f_icon}
        # Detect when camera/party stops moving so we do not hang for 18 s.
        sample = rgb[
            int(ctx["height"] * 0.30):int(ctx["height"] * 0.70):8,
            int(ctx["width"] * 0.30):int(ctx["width"] * 0.70):8,
        ].astype(np.int16)
        if last_center is not None:
            diff = float(np.abs(sample - last_center).mean())
            if diff < 1.2:
                if still_since is None:
                    still_since = time.monotonic()
                elif time.monotonic() - still_since >= 2.2:
                    return {
                        "ok": False,
                        "reason": "autowalk_stopped_off_pad",
                        "f_icon": f_icon,
                    }
            else:
                still_since = None
        last_center = sample
    return {"ok": False, "reason": "autowalk_timeout"}


def _collect_reach_pad_off_circle(ctx: dict[str, Any], deadline: float) -> dict[str, Any]:
    """Off-pad recovery following SC's exact M-map 3-branch flow.

    1. Open upper-left round minimap (M map).
    2. Classify current map (2 ms pure pixel, zero OCR):
       - ``safe`` or ``battle (hunting)``: click teleport-circle icon on M map
         to auto-walk onto it (abort immediately on ``combat_triggered``).
       - ``battle (normal)``: close M map and cast slot-5 teleport skill to
         open 移动魔法阵 directly without walking (zero combat risk).
    """
    opened = _collect_open_region_map(ctx)
    if not opened.get("ok"):
        return {"ok": False, "reason": opened.get("reason") or "region_map_not_opened"}
    rgb = opened["rgb"]
    info = _region_map_classify(rgb, ctx["width"], ctx["height"])
    kind = info["kind"]
    is_hunting = info["is_hunting"]

    if kind == "safe" or (kind == "battle" and is_hunting):
        icons = _region_map_find_teleport_icons(rgb, ctx["width"], ctx["height"])
        if not icons:
            _collect_close_region_map(ctx, timeout=1.5)
            return {
                "ok": False,
                "reason": "region_map_no_teleport_icon",
                "region_map": info,
            }
        walk = _collect_autowalk_via_region_map(ctx, icons[0], deadline)
        walk["region_map"] = info
        walk["route"] = "region_map_autowalk"
        walk["icon"] = icons[0]
        return walk

    if kind == "battle" and not is_hunting:
        _collect_close_region_map(ctx, timeout=2.0)
        cast = cast_teleport_skill_bd2(slot=COLLECT_SLOT_TELEPORT)
        if cast.get("ok"):
            return {
                "ok": True,
                "reason": "opened_map_via_teleport_skill",
                "route": "teleport_skill_5",
                "region_map": info,
                "map_open": True,
                "teleport": cast,
            }
        return {
            "ok": False,
            "reason": "teleport_skill_failed",
            "route": "teleport_skill_5",
            "region_map": info,
            "teleport": cast,
        }

    _collect_close_region_map(ctx, timeout=1.5)
    return {
        "ok": False,
        "reason": "region_map_unclassified",
        "region_map": info,
    }


def _collect_is_inn_label(label: str | None) -> bool:
    """Return True when a safe-page footer names an inn/indoor safe room."""
    text = (label or "").strip()
    return any(kw in text for kw in COLLECT_NON_TOWN_KEYWORDS)


def _collect_pages_match(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Return True when two teleport-map page snapshots represent the same page."""
    la = (a.get("page_label") or "").strip()
    lb = (b.get("page_label") or "").strip()
    ia = int(a.get("page_index") or 0)
    ib = int(b.get("page_index") or 0)
    if la and lb:
        if la != lb:
            return False
        if ia > 0 and ib > 0:
            return ia == ib
        return True
    if ia > 0 and ib > 0:
        return ia == ib and a.get("page_kind") == b.get("page_kind")
    return False


def _collect_ctx() -> dict[str, Any]:
    hwnd, _pid = _find_game_window()
    _focus_game(hwnd)
    left, top, width, height = _client_bounds(hwnd)
    return {"hwnd": hwnd, "left": left, "top": top, "width": width, "height": height}


def _collect_grab(ctx: dict[str, Any]):
    import numpy as np

    img = _grab_client(
        ctx["left"], ctx["top"], ctx["width"], ctx["height"], hwnd=ctx.get("hwnd")
    )
    return img, np.asarray(img)


def _collect_search_seconds(img, slot: dict[str, Any]) -> int | None:
    """Read the countdown printed on the 探查 icon; None means search is off.

    Measured 2026-12-07: while the buff runs the icon carries a large white
    number (94 -> 59 -> 178 after a re-cast, one tick per second); once it
    expires the number is gone and OCR returns a single low-score glyph.
    """
    cx, cy = slot["center"]["x"], slot["center"]["y"]
    r = max(24, int(slot["radius"] * 0.9))
    x0, y0 = max(0, cx - r), max(0, cy - r)
    crop = img.crop((x0, y0, min(img.width, cx + r), min(img.height, cy + r)))
    best = None
    for box in _cassette_ocr(crop, origin=(x0, y0), scale=COLLECT_SEARCH_OCR_SCALE, border=8):
        text = box["text"]
        if box["score"] < 0.6 or not (text.isascii() and text.isdigit()):
            continue
        value = int(text)
        if 1 <= value <= 999 and (best is None or value > best):
            best = value
    return best


def _collect_skills(ctx: dict[str, Any], with_search: bool = True) -> dict[str, Any]:
    """Skill bar readout plus the 探查 countdown, on one captured frame.

    ``with_search=False`` skips the slot-1 OCR, which is the slow part (~1 s);
    use it when only the bright/dark states matter.
    """
    img, rgb = _collect_grab(ctx)
    anchor = _skill_find_anchor(rgb, ctx["width"], ctx["height"])
    if anchor is None:
        return {"ok": False, "reason": "skill_bar_not_visible", "image": img}
    states = _skill_analyse(rgb, ctx["width"], ctx["height"], anchor)
    states["image"] = img
    states["anchor_obj"] = anchor
    states["on_pad"] = bool(
        _teleport_f_read(rgb, ctx["width"], ctx["height"], anchor)["is_hand"]
    )
    if with_search:
        states["search_seconds"] = _collect_search_seconds(img, states["skills"][0])
    return states


def _collect_group_labels(ctx: dict[str, Any]) -> int:
    """Count the ``used/limit`` labels printed on the skill bar.

    Only skill group 2 carries the 吸收 / 召集 / 制服 counters, so two or more
    matches prove group 2 is on screen. That matters because the golden-anchor
    reading gets it wrong now and then: measured twice on 剧情5 it folded to
    group 1, and the tool then clicked the group button and landed on group 3
    (all five slots dark, every press lost).
    """
    import re as _re

    img, _rgb = _collect_grab(ctx)
    x0 = int(ctx["width"] * 0.72)
    y0 = int(ctx["height"] * 0.60)
    crop = img.crop((x0, y0, int(ctx["width"] * 0.99), int(ctx["height"] * 0.99)))
    boxes = _cassette_ocr(crop, origin=(x0, y0), scale=2.0, border=0)
    return sum(1 for b in boxes if _re.fullmatch(r"\d+/\d+", b["raw"].strip()))


def _collect_ensure_group(ctx: dict[str, Any]) -> dict[str, Any]:
    """Make sure the taught group-2 layout is on screen before any press."""
    states = _collect_skills(ctx)
    if not states.get("ok"):
        return states
    if _collect_group_labels(ctx) >= 2:
        states["group_source"] = "labels"
        states["group_switched"] = False
        return states
    last: dict[str, Any] = states
    for attempt in range(2):
        win_input.click(
            ctx["left"] + int(ctx["width"] * COLLECT_GROUP_BTN_RATIO[0]),
            ctx["top"] + int(ctx["height"] * COLLECT_GROUP_BTN_RATIO[1]),
        )
        time.sleep(0.9)
        last = _collect_skills(ctx)
        if not last.get("ok"):
            return last
        if _collect_group_labels(ctx) >= 2:
            last["group_source"] = "labels"
            last["group_switched"] = True
            last["switch_attempts"] = attempt + 1
            return last
    return {
        "ok": False,
        "reason": "group_not_switched",
        "selected_group": last.get("selected_group"),
        "message": (
            "Skill group 2 (吸收 / 召集 / 制服) is not on screen after two "
            "clicks on the middle group button; switch it by hand."
        ),
    }


def _collect_gold_ring(ctx: dict[str, Any]) -> dict[str, Any] | None:
    """Find the gold-ring landing spot that a town-layout safe page uses.

    Measured 2026-12-07 on 剧情5 page 1 (``安全 亚拉里克城``): the destination is
    a gold circle with the amber triangle above it and **no** white number chip,
    so the numbered-marker detector finds nothing and ``teleport_map_go_bd2``
    answers ``no_marker``. The ring is still a large saturated gold blob, which
    is what this looks for. Returns ``None`` when nothing that big is on the map.
    """
    import cv2
    import numpy as np

    _img, rgb = _collect_grab(ctx)
    width, height = ctx["width"], ctx["height"]
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    mask = (
        (hsv[:, :, 0] >= 12) & (hsv[:, :, 0] <= 45)
        & (hsv[:, :, 1] > 110) & (hsv[:, :, 2] > 150)
    ).astype(np.uint8)
    mask[: int(height * 0.10), :] = 0
    mask[int(height * 0.86):, :] = 0
    mask[:, : int(width * 0.12)] = 0
    mask[:, int(width * 0.88):] = 0
    count, _labels, stats, centers = cv2.connectedComponentsWithStats(mask)
    best = None
    for i in range(1, count):
        x, y, bw, bh, area = stats[i]
        if not (500 <= area <= 40000):
            continue
        if not (0.55 <= bw / max(1, bh) <= 1.9):
            continue
        radius = float((bw + bh) / 4.0)
        if not (22.0 <= radius <= 130.0):
            continue
        if best is None or area > best["area"]:
            best = {
                "area": int(area),
                "radius": round(radius, 1),
                "center": {
                    "x": int(round(float(centers[i][0]))),
                    "y": int(round(float(centers[i][1]))),
                },
            }
    return best


def _collect_travel_town(
    ctx: dict[str, Any],
    position: int = 1,
    *,
    target_label: str | None = None,
    target_index: int | None = None,
    page_count: int | None = None,
) -> dict[str, Any]:
    """Turn to the town page and land on it - numbered marker or gold ring."""
    turned = _collect_goto_position(
        ctx,
        position,
        target_label=target_label,
        target_index=target_index,
        page_count=page_count,
    )
    if not turned.get("ok"):
        return turned
    page = turned["page"]
    if page.get("page_kind") != "safe" or _collect_is_inn_label(page.get("page_label")):
        return {
            "ok": False,
            "reason": "town_page_mismatch",
            "page": page,
            "message": (
                f"Refusing to travel: landed on {page.get('page_label')!r} "
                f"(kind={page.get('page_kind')!r}), which is not the safe town."
            ),
        }
    if page["markers"]:
        result = teleport_map_go_bd2(index=1)
        result["via"] = "marker"
        return result
    ring = _collect_gold_ring(ctx)
    if ring is None:
        return {
            "ok": False,
            "reason": "no_marker",
            "page": page,
            "message": "No numbered marker and no gold ring on this page.",
        }
    win_input.click(ctx["left"] + ring["center"]["x"], ctx["top"] + ring["center"]["y"])
    for _ in range(12):
        time.sleep(0.6)
        img, _rgb = _collect_grab(ctx)
        title = _teleport_map_text(
            img, ctx["width"], ctx["height"], TELEPORT_MAP_TITLE_REGION
        )
        if "移动魔法阵" not in title:
            # Wait out black fade-out / fade-in frames before checking on_pad,
            # matching teleport_map_go_bd2 (avoids town_not_on_circle false negatives).
            for _ in range(10):
                img2, rgb2 = _collect_grab(ctx)
                import numpy as _np
                gray_p95 = float(_np.percentile(rgb2.mean(axis=2), 95))
                if gray_p95 >= 40.0:
                    time.sleep(0.45)
                    break
                time.sleep(0.45)
            return {
                "ok": True,
                "reason": "travelled",
                "via": "gold_ring",
                "ring": ring,
                "on_pad": _collect_on_pad(ctx),
            }
    return {"ok": False, "reason": "travel_not_confirmed", "via": "gold_ring", "ring": ring}


def _collect_settle_on_pad(ctx: dict[str, Any]) -> dict[str, Any]:
    """After a travel, walk onto the ring when the drop-off missed it.

    Measured 2026-12-07 on 剧情5: both the cassette entry and the return landed
    the party just off the ring, and the direction that looks right on screen is
    not the one that works - the ring looked *below* the party while ``s`` walked
    away and ``w`` walked on. A few short steps are tried in turn, re-reading the
    F icon after each.
    """
    if _collect_on_pad(ctx):
        return {"on_pad": True, "walked": False}
    for keys in (["w"], ["s"], ["a"], ["d"]):
        walked = walk_onto_teleport_circle_bd2(
            keys=keys, seconds=0.28, max_steps=2, settle=0.5
        )
        if walked.get("ok"):
            return {
                "on_pad": True,
                "walked": True,
                "keys": keys,
                "steps": walked.get("steps"),
            }
    return {"on_pad": False, "walked": True}


def _collect_press(ctx: dict[str, Any], states: dict[str, Any], slot: int) -> dict[str, Any]:
    """Press one skill slot and verify it dimmed (the taught "used" signal).

    A press is swallowed when the previous collection animation is still
    playing (measured 2026-12-07 on 禁地矿山: 召集 stayed bright right after
    吸收 and only dimmed when pressed again on a settled frame). A successful
    press always dims the icon within ~2 s, so a slot that is still bright
    after the poll gets exactly one more click, then the result is reported.
    """
    entry = next((s for s in states["skills"] if s["slot"] == slot), None)
    if entry is None or not entry["clickable"]:
        return {
            "slot": slot,
            "pressed": False,
            "reason": "not_clickable",
            "state": entry["state"] if entry else "missing",
        }
    state_after = entry["state"]
    if slot == COLLECT_SLOT_SEARCH:
        click_xy = (
            ctx["left"] + int(ctx["width"] * COLLECT_SLOT1_CLICK_RATIO[0]),
            ctx["top"] + int(ctx["height"] * COLLECT_SLOT1_CLICK_RATIO[1]),
        )
    else:
        click_xy = (
            ctx["left"] + entry["center"]["x"],
            ctx["top"] + entry["center"]["y"],
        )
    for attempt in range(2):
        if attempt == 1 and slot == COLLECT_SLOT_SEARCH:
            # Second try: the reported centroid, in case the bar moved.
            win_input.click(
                ctx["left"] + entry["center"]["x"], ctx["top"] + entry["center"]["y"]
            )
        else:
            win_input.click(*click_xy)
        deadline = time.monotonic() + 2.2
        while time.monotonic() < deadline:
            time.sleep(0.12)
            after = _collect_skills(ctx, with_search=False)
            if not after.get("ok"):
                break
            entry_after = next(s for s in after["skills"] if s["slot"] == slot)
            state_after = entry_after["state"]
            if state_after == "dark":
                time.sleep(0.35)  # brief settle so the next click is not swallowed
                return {
                    "slot": slot,
                    "pressed": True,
                    "attempts": attempt + 1,
                    "state_after": "dark",
                    "used": True,
                }
    return {
        "slot": slot,
        "pressed": True,
        "attempts": 2,
        "state_after": state_after,
        "used": False,
        "reason": "press_not_registered",
    }


def _collect_ensure_search(ctx: dict[str, Any]) -> dict[str, Any]:
    """Make sure 探查 (slot 1) is running; 吸收 must not be pressed without it.

    Unlike slots 2/3/4, 探查 stays bright with a countdown when active and
    clicking it a second time toggles it OFF. Never route slot 1 through
    ``_collect_press`` (which retries until dark and can toggle 探查 back off).
    """
    states = _collect_skills(ctx)
    if not states.get("ok"):
        return {"ok": False, "reason": states.get("reason") or "skill_bar_not_visible"}
    seconds = states.get("search_seconds")
    if seconds is not None and seconds >= 6:
        return {"ok": True, "action": "already_on", "seconds": seconds}
    if seconds is not None:
        # Wait out the final few seconds of the old buff rather than toggling it off.
        time.sleep(min(6.5, seconds + 0.5))
        states = _collect_skills(ctx)
        if not states.get("ok"):
            return {"ok": False, "reason": states.get("reason") or "skill_bar_not_visible"}
        if states.get("search_seconds") is not None:
            return {"ok": True, "action": "already_on", "seconds": states["search_seconds"]}

    entry = next((s for s in states["skills"] if s["slot"] == COLLECT_SLOT_SEARCH), None)
    if entry is None or not entry["clickable"]:
        return {"ok": False, "reason": "search_not_clickable"}

    # Try once at the calibrated ratio, then only fall back to centroid if still off.
    click_points = [
        (
            ctx["left"] + int(ctx["width"] * COLLECT_SLOT1_CLICK_RATIO[0]),
            ctx["top"] + int(ctx["height"] * COLLECT_SLOT1_CLICK_RATIO[1]),
        ),
        (ctx["left"] + entry["center"]["x"], ctx["top"] + entry["center"]["y"]),
    ]
    for attempt, (px, py) in enumerate(click_points, start=1):
        win_input.click(px, py)
        poll_end = time.monotonic() + 2.0
        while time.monotonic() < poll_end:
            time.sleep(0.25)
            after = _collect_skills(ctx)
            if after.get("ok") and after.get("search_seconds") is not None:
                return {
                    "ok": True,
                    "action": "cast",
                    "attempts": attempt,
                    "seconds": after["search_seconds"],
                }
    return {"ok": False, "reason": "search_not_on"}


def _collect_page(ctx: dict[str, Any]) -> dict[str, Any]:
    """Read the open teleport map's page model (no input)."""
    img, _rgb = _collect_grab(ctx)
    state = _teleport_map_state(img, ctx["width"], ctx["height"], with_markers=True)
    state["title"] = _teleport_map_text(
        img, ctx["width"], ctx["height"], TELEPORT_MAP_TITLE_REGION
    )
    return state


def _collect_turn_once(ctx: dict[str, Any], page: dict[str, Any], direction: str) -> dict[str, Any] | None:
    """Click one page arrow; return the next page, or None when the row ends.

    A page that does not change means the row ended on that side (the arrows are
    dead at both ends), which is the only reliable "edge" test: the pill row's
    index is off by one on some pages (剧情3's town page read index 2 with no
    left arrow on screen). Retries once when unchanged to tolerate a swallowed
    click or slow page transition before concluding the row ended.
    """
    fx, fy = COLLECT_MAP_ARROW_RIGHT if direction == "right" else COLLECT_MAP_ARROW_LEFT
    px = ctx["left"] + int(ctx["width"] * fx)
    py = ctx["top"] + int(ctx["height"] * fy)
    for attempt in range(2):
        win_input.click(px, py)
        time.sleep(0.55 if attempt == 0 else 0.75)
        after = _collect_page(ctx)
        same = (
            after["page_index"] == page["page_index"]
            and after["page_label"] == page["page_label"]
            and len(after["markers"]) == len(page["markers"])
        )
        if not same:
            return after
    return None


def _collect_order_scanned_pages(seen: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rotate a cyclically scanned page list so page 1 (the safe town) is index 0."""
    if len(seen) <= 1:
        return list(seen)

    # 1. Best signal: exact page_index == 1 from the pill row (prefer safe non-inn
    #    if OCR/pill detection ever produced duplicate index 1).
    idx1 = [i for i, p in enumerate(seen) if int(p.get("page_index") or 0) == 1]
    if len(idx1) == 1:
        start = idx1[0]
        return seen[start:] + seen[:start]
    if len(idx1) > 1:
        safe_idx1 = [
            i for i in idx1
            if seen[i].get("page_kind") == "safe"
            and not _collect_is_inn_label(seen[i].get("page_label"))
        ]
        start = safe_idx1[0] if safe_idx1 else idx1[0]
        return seen[start:] + seen[:start]

    # 2. Wrap boundary in page_index (e.g. 5 -> 2 if page 1's pill misread).
    for i in range(len(seen)):
        prev_idx = int(seen[i - 1].get("page_index") or 0)
        cur_idx = int(seen[i].get("page_index") or 0)
        if prev_idx > 0 and cur_idx > 0 and cur_idx < prev_idx:
            return seen[i:] + seen[:i]

    # 3. Last fallback: first safe page that is not an inn.
    for i, p in enumerate(seen):
        if p.get("page_kind") == "safe" and not _collect_is_inn_label(p.get("page_label")):
            return seen[i:] + seen[:i]
    return list(seen)


def _collect_scan_pages(ctx: dict[str, Any]) -> dict[str, Any]:
    """Enumerate all unique pages on the open teleport map (cyclic or bounded).

    As of 2026-12-29 the teleport map wraps cyclically at both ends: clicking
    left on page 1 (``安全 卢戈镇``) jumps to page 5 (``战斗 野猪洞穴``), so
    clicking left ``COLLECT_TURN_LIMIT`` times never stops at an edge and can
    land on page 4 (``安全 卢戈旅馆``). Instead, step right one page at a time
    until the scan returns to the starting page (completing one full cycle), or
    if an un-wrapped right edge is hit, walk left to collect any earlier pages.
    Then rotate the unique page list so page 1 is at index 0.
    """
    first = _collect_page(ctx)
    if "移动魔法阵" not in (first.get("title") or ""):
        return {"ok": False, "reason": "map_not_open", "page": first}

    reported_count = int(first.get("page_count") or 0)
    max_steps = min(14, max(COLLECT_TURN_LIMIT, reported_count + 2))

    seen: list[dict[str, Any]] = [first]
    cur = first
    cyclic = False
    hit_right_edge = False

    for _ in range(max_steps):
        nxt = _collect_turn_once(ctx, cur, "right")
        if nxt is None:
            hit_right_edge = True
            break
        if _collect_pages_match(nxt, seen[0]):
            cyclic = True
            break
        if any(_collect_pages_match(nxt, p) for p in seen):
            cyclic = True
            break
        seen.append(nxt)
        cur = nxt

    if hit_right_edge:
        # Non-cyclic map: walk left from the right edge to pick up pages before
        # ``first`` in true left-to-right order.
        left_pages: list[dict[str, Any]] = []
        for _ in range(max_steps + len(seen)):
            nxt = _collect_turn_once(ctx, cur, "left")
            if nxt is None:
                break
            cur = nxt
            if not any(_collect_pages_match(nxt, p) for p in seen) and not any(
                _collect_pages_match(nxt, p) for p in left_pages
            ):
                left_pages.append(nxt)
        pages = list(reversed(left_pages)) + seen
    else:
        pages = _collect_order_scanned_pages(seen)

    town_pos = None
    for i, p in enumerate(pages):
        if p.get("page_kind") == "safe" and not _collect_is_inn_label(p.get("page_label")):
            town_pos = i + 1
            break
    town_page = pages[town_pos - 1] if town_pos is not None else pages[0]
    opened_leftmost = _collect_pages_match(first, town_page)

    battles = [
        {"position": i + 1, "page": p}
        for i, p in enumerate(pages)
        if p["page_kind"] == "battle"
    ]
    return {
        "ok": True,
        "cyclic": cyclic,
        "opened_index": first["page_index"],
        "opened_label": first["page_label"],
        "opened_leftmost": opened_leftmost,
        "town_position": town_pos,
        "pages": pages,
        "battles": battles,
    }


def _collect_goto_position(
    ctx: dict[str, Any],
    position: int,
    *,
    target_label: str | None = None,
    target_index: int | None = None,
    page_count: int | None = None,
) -> dict[str, Any]:
    """Turn the open map to the target page by label/index (cyclic-safe)."""
    start = _collect_page(ctx)
    if "移动魔法阵" not in (start.get("title") or ""):
        return {"ok": False, "reason": "map_not_open", "page": start}

    tgt_label = (target_label or "").strip()
    tgt_idx = int(target_index or position or 0)

    def _matches(p: dict[str, Any]) -> bool:
        p_label = (p.get("page_label") or "").strip()
        p_idx = int(p.get("page_index") or 0)
        if tgt_label:
            if p_label == tgt_label:
                return True
            return False
        return tgt_idx > 0 and p_idx == tgt_idx

    if _matches(start):
        return {"ok": True, "page": start, "position": position, "steps": 0}

    n = int(page_count or start.get("page_count") or 0)
    cur_idx = int(start.get("page_index") or 0)
    if n >= 2 and cur_idx > 0 and tgt_idx > 0:
        right_dist = (tgt_idx - cur_idx) % n
        left_dist = (cur_idx - tgt_idx) % n
        direction = "right" if right_dist <= left_dist else "left"
    else:
        direction = "right"

    max_steps = min(14, max(COLLECT_TURN_LIMIT, n + 2))
    cur = start
    flipped = False
    for step in range(1, max_steps + 1):
        nxt = _collect_turn_once(ctx, cur, direction)
        if nxt is None:
            if flipped:
                break
            flipped = True
            direction = "left" if direction == "right" else "right"
            continue
        if _matches(nxt):
            return {"ok": True, "page": nxt, "position": position, "steps": step}
        if not flipped and _collect_pages_match(nxt, start):
            # Completed a full cycle without matching the target.
            break
        cur = nxt

    return {
        "ok": False,
        "reason": "page_not_reached",
        "page": cur,
        "target_position": position,
        "target_label": target_label,
        "target_index": tgt_idx,
    }


def _collect_close_map(ctx: dict[str, Any]) -> dict[str, Any]:
    """Close the teleport map with its back arrow and confirm the field is back."""
    win_input.click(
        ctx["left"] + int(ctx["width"] * COLLECT_MAP_BACK[0]),
        ctx["top"] + int(ctx["height"] * COLLECT_MAP_BACK[1]),
    )
    time.sleep(0.7)
    title = ""
    for _ in range(4):
        img, _rgb = _collect_grab(ctx)
        title = _teleport_map_text(img, ctx["width"], ctx["height"], TELEPORT_MAP_TITLE_REGION)
        if "移动魔法阵" not in title:
            return {"ok": True, "title": title}
        time.sleep(0.5)
    return {"ok": False, "reason": "map_not_closed", "title": title}


def _collect_open_map(ctx: dict[str, Any], timeout: float = 12.0, tries: int = 2) -> dict[str, Any]:
    """Open the map from the circle, tolerating a click swallowed by an animation.

    ``open_teleport_map_bd2`` presses F exactly once, which is right for a
    one-shot action but loses the press when the previous collection animation
    is still playing (measured 2026-12-07 right after 吸收 in town). Opening a
    map is free and idempotent, so settle first and retry at most ``tries``.
    If the party really left the circle, fall back to the teleport skill once.
    """
    last: dict[str, Any] = {"ok": False, "reason": "map_not_opened"}
    for attempt in range(max(1, tries)):
        states = _collect_skills(ctx, with_search=False)
        if not states.get("ok"):
            return {"ok": False, "reason": states.get("reason") or "skill_bar_not_visible"}
        if not states.get("on_pad"):
            # A cast animation hides the F icon for longer than 1.2 s: measured
            # 2026-12-07 on 剧情5, pressing 探查 made the tool answer
            # not_on_teleport_circle although the party never left the ring.
            time.sleep(2.5)
            states = _collect_skills(ctx, with_search=False)
            if not states.get("ok"):
                return {"ok": False, "reason": states.get("reason") or "skill_bar_not_visible"}
            if not states.get("on_pad"):
                cast = cast_teleport_skill_bd2(slot=COLLECT_SLOT_TELEPORT)
                cast["opened_by"] = "skill_fallback"
                if cast.get("ok"):
                    return cast
                return {
                    "ok": False,
                    "reason": "not_on_teleport_circle",
                    "teleport": cast,
                    "message": (
                        "The party is not on a circle and the teleport skill did not "
                        "open the map either. Walk back onto the circle and retry."
                    ),
                }
        time.sleep(0.8)
        last = open_teleport_map_bd2(timeout=timeout)
        if last.get("ok"):
            if attempt:
                last["attempts"] = attempt + 1
            return last
        if last.get("reason") != "map_not_opened":
            return last
        time.sleep(1.0)
    return last


def _collect_map_is_open_fast(img, rgb, width: int, height: int) -> bool:
    """3 ms pure-pixel check: is the 移动魔法阵 teleport map currently open?"""
    if _skill_find_anchor(rgb, width, height) is not None:
        return False
    if _region_map_is_open(rgb, width, height):
        return False
    dashes = _teleport_map_dashes(img, width, height)
    if dashes["count"] < 2:
        return False
    prefix = _teleport_map_prefix(img, width, height)
    return prefix["colour"] in ("red", "green")


def _collect_page_fast(
    ctx: dict[str, Any], *, with_markers: bool = True, with_label: bool = False
) -> dict[str, Any]:
    """Read the open teleport map page in ~5 ms (zero OCR by default)."""
    import numpy as np

    img, rgb = _collect_grab(ctx)
    width, height = ctx["width"], ctx["height"]
    dashes = _teleport_map_dashes(img, width, height)
    prefix = _teleport_map_prefix(img, width, height)
    kind = {"red": "battle", "green": "safe"}.get(prefix["colour"], "unknown")
    markers = (
        _teleport_map_markers(img, width, height, with_numbers=False)
        if with_markers
        else []
    )
    # Compact footer pixel signature to detect page change even if pill index misreads.
    footer_sig = rgb[
        int(height * 0.885):int(height * 0.940):4,
        int(width * 0.30):int(width * 0.70):4,
    ].astype(np.int16)
    label = (
        _teleport_map_text(img, width, height, TELEPORT_MAP_FOOTER_REGION)
        if with_label
        else ""
    )
    return {
        "open": dashes["count"] >= 2 and prefix["colour"] in ("red", "green"),
        "page_index": dashes["index"],
        "page_count": dashes["count"],
        "page_kind": kind,
        "prefix": prefix["prefix"],
        "page_label": label,
        "markers": markers,
        "_footer_sig": footer_sig,
    }


def _collect_open_map_fast(ctx: dict[str, Any], timeout: float = 8.0) -> dict[str, Any]:
    """Open 移动魔法阵 from the pad with 80 ms polling (click F + 'f' fallback)."""
    img, rgb = _collect_grab(ctx)
    if _collect_map_is_open_fast(img, rgb, ctx["width"], ctx["height"]):
        page = _collect_page_fast(ctx)
        page.update({"ok": True, "opened_by": "already_open"})
        return page

    anchor = _skill_find_anchor(rgb, ctx["width"], ctx["height"])
    if anchor is None:
        return {"ok": False, "reason": "skill_bar_not_visible"}
    f_icon = _teleport_f_read(rgb, ctx["width"], ctx["height"], anchor)
    if not f_icon["is_hand"]:
        # A recent skill cast can briefly hide the F icon; wait up to 1.8 s.
        wait_end = time.monotonic() + 1.8
        while time.monotonic() < wait_end:
            time.sleep(0.12)
            _i, rgb = _collect_grab(ctx)
            anchor = _skill_find_anchor(rgb, ctx["width"], ctx["height"])
            if anchor is None:
                continue
            f_icon = _teleport_f_read(rgb, ctx["width"], ctx["height"], anchor)
            if f_icon["is_hand"]:
                break
        if not f_icon["is_hand"]:
            return {"ok": False, "reason": "not_on_teleport_circle", "f_icon": f_icon}

    win_input.click(ctx["left"] + f_icon["center"]["x"], ctx["top"] + f_icon["center"]["y"])
    deadline = time.monotonic() + timeout
    fallback_at = time.monotonic() + 1.2
    used_fallback = False
    while time.monotonic() < deadline:
        time.sleep(0.08)
        img, rgb = _collect_grab(ctx)
        if _collect_map_is_open_fast(img, rgb, ctx["width"], ctx["height"]):
            time.sleep(0.25)  # let map fade-in settle before clicking page arrows
            page = _collect_page_fast(ctx)
            page.update({
                "ok": True,
                "opened_by": "key_f_fallback" if used_fallback else "click",
            })
            return page
        if not used_fallback and time.monotonic() >= fallback_at:
            used_fallback = True
            win_input.press_key("f")
    return {"ok": False, "reason": "map_not_opened"}


def _collect_close_map_fast(ctx: dict[str, Any], timeout: float = 3.0) -> dict[str, Any]:
    """Close 移动魔法阵 via its back arrow and poll 80 ms until field bar returns."""
    win_input.click(
        ctx["left"] + int(ctx["width"] * COLLECT_MAP_BACK[0]),
        ctx["top"] + int(ctx["height"] * COLLECT_MAP_BACK[1]),
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.08)
        _img, rgb = _collect_grab(ctx)
        if _skill_find_anchor(rgb, ctx["width"], ctx["height"]) is not None:
            return {"ok": True}
    return {"ok": False, "reason": "map_not_closed"}


def _collect_turn_fast(
    ctx: dict[str, Any], prev_page: dict[str, Any], direction: str
) -> dict[str, Any] | None:
    """Click left/right arrow and poll 60 ms until page_index or footer pixels change."""
    import numpy as np

    fx, fy = COLLECT_MAP_ARROW_RIGHT if direction == "right" else COLLECT_MAP_ARROW_LEFT
    px = ctx["left"] + int(ctx["width"] * fx)
    py = ctx["top"] + int(ctx["height"] * fy)
    prev_idx = prev_page.get("page_index")
    prev_sig = prev_page.get("_footer_sig")

    for _attempt in range(3):
        win_input.click(px, py)
        wait_end = time.monotonic() + 0.9
        while time.monotonic() < wait_end:
            time.sleep(0.06)
            after = _collect_page_fast(ctx, with_markers=True, with_label=False)
            if not after.get("open"):
                continue
            idx_changed = after["page_index"] != prev_idx and after["page_index"] > 0
            sig_changed = False
            if prev_sig is not None and after.get("_footer_sig") is not None:
                if prev_sig.shape == after["_footer_sig"].shape:
                    sig_changed = float(np.abs(after["_footer_sig"] - prev_sig).mean()) >= 3.5
            if idx_changed or sig_changed:
                return after
        time.sleep(0.15)
    return None


def _collect_travel_page_fast(ctx: dict[str, Any], page: dict[str, Any]) -> dict[str, Any]:
    """Click marker 1 (or gold ring) on the current teleport-map page and wait for lit field."""
    import numpy as np

    via = "marker"
    if page.get("markers"):
        pt = page["markers"][0]["ring_center"]
    else:
        ring = _collect_gold_ring(ctx)
        if ring is None:
            return {"ok": False, "reason": "no_marker"}
        pt = ring["center"]
        via = "gold_ring"

    win_input.click(ctx["left"] + pt["x"], ctx["top"] + pt["y"])
    deadline = time.monotonic() + 10.0
    confirmed_modal = False
    while time.monotonic() < deadline:
        time.sleep(0.10)
        img, rgb = _collect_grab(ctx)
        # Handle `生成魔法阵` modal if it appears on a safe page.
        if not confirmed_modal and _teleport_confirm_dialog(img, ctx["width"], ctx["height"]):
            confirmed_modal = True
            win_input.click(
                ctx["left"] + int(ctx["width"] * 0.562),
                ctx["top"] + int(ctx["height"] * 0.593),
            )
            continue
        if _skill_find_anchor(rgb, ctx["width"], ctx["height"]) is not None:
            gray_p95 = float(np.percentile(rgb.mean(axis=2), 95))
            if gray_p95 >= 40.0:
                time.sleep(0.25)
                return {
                    "ok": True,
                    "reason": "travelled",
                    "via": via,
                    "generated_circle": confirmed_modal,
                    "on_pad": _collect_on_pad(ctx),
                }
    return {"ok": False, "reason": "travel_not_confirmed", "via": via}


def _collect_goto_town_fast(ctx: dict[str, Any], cur_page: dict[str, Any]) -> dict[str, Any]:
    """Turn to Page 1 (safe town, never an inn) using shortest cyclic path.

    Uses 1 single OCR check on the candidate page ONLY to guarantee it is not an
    inn (`旅馆`/`酒馆`/`宿屋`/`客栈`), keeping all turning steps zero-OCR.
    """
    def _is_valid_town(p: dict[str, Any]) -> tuple[bool, str]:
        if p.get("page_kind") != "safe":
            return False, ""
        img, _rgb = _collect_grab(ctx)
        label = _teleport_map_text(img, ctx["width"], ctx["height"], TELEPORT_MAP_FOOTER_REGION)
        if _collect_is_inn_label(label):
            return False, label
        return True, label

    page = cur_page
    n = int(page.get("page_count") or 5)
    idx = int(page.get("page_index") or 0)
    if idx == 1 and page.get("page_kind") == "safe":
        ok_town, label = _is_valid_town(page)
        if ok_town:
            page["page_label"] = label
            return {"ok": True, "page": page, "steps": 0}

    # Pick shortest cyclic direction toward page 1.
    if n >= 2 and idx > 1:
        right_dist = (1 - idx) % n
        left_dist = (idx - 1) % n
        direction = "right" if right_dist <= left_dist else "left"
    else:
        direction = "left"

    max_steps = min(10, max(6, n + 1))
    flipped = False
    for step in range(1, max_steps + 1):
        nxt = _collect_turn_fast(ctx, page, direction)
        if nxt is None:
            if flipped:
                break
            flipped = True
            direction = "left" if direction == "right" else "right"
            continue
        page = nxt
        if page.get("page_kind") == "safe":
            # Only accept page_index == 1 (or verify non-inn if pill index misread).
            if page.get("page_index") in (1, 0) or step >= n:
                ok_town, label = _is_valid_town(page)
                if ok_town:
                    page["page_label"] = label
                    return {"ok": True, "page": page, "steps": step}
    return {"ok": False, "reason": "safe_page_not_found", "page": page}


def _collect_goto_next_battle_fast(ctx: dict[str, Any], cur_page: dict[str, Any]) -> dict[str, Any]:
    """Step right one page at a time (1 ms red-prefix check, zero OCR) to the next battle page."""
    page = cur_page
    for step in range(1, 5):
        nxt = _collect_turn_fast(ctx, page, "right")
        if nxt is None:
            return {"ok": False, "reason": "battle_page_not_found", "page": page}
        page = nxt
        if page.get("page_kind") == "battle":
            return {"ok": True, "page": page, "steps": step}
    return {"ok": False, "reason": "battle_page_not_found", "page": page}


def _collect_on_pad(ctx: dict[str, Any]) -> bool:
    states = _collect_skills(ctx, with_search=False)
    return bool(states.get("ok") and states.get("on_pad"))


@mcp.tool()
def collect_map_bd2(timeout: float = 240.0, dry_run: bool = False) -> dict[str, Any]:
    """跑图收菜 (fast zero-OCR deterministic pipeline + M-map off-pad recovery).

    Flow (SC, 2026-12-29):
    1. Switch to skill group 2 first.
    2. Check if standing on a teleport circle (`f_kind == "hand"`):
       - If NOT on a circle, open the upper-left round minimap (M region map):
         * safe map -> click teleport-circle icon on M map to auto-walk onto it
         * battle (hunting map: red no-Roman + bottom-left material icons) ->
           click teleport-circle icon on M map to auto-walk onto it
         * battle (normal 战斗Ⅰ/Ⅱ) -> close M map & cast slot-5 teleport skill
         If combat is triggered during auto-walk, stop immediately and report.
    3. Fast on-pad pipeline (zero OCR during page turns, millisecond polling):
       - Page 1 safe town (non-inn verified): `探查` (slot 1) + `吸收` (slot 2)
       - Next red battle page (`战斗Ⅰ`): travel -> `吸收` / `召集` / `制服`
       - Next red battle page (`战斗Ⅱ`): travel -> `吸收` / `召集` / `制服`
       - Page 1 safe town: travel back and confirm on pad.
    """
    deadline = time.monotonic() + max(60.0, min(600.0, float(timeout)))
    steps: list[dict[str, Any]] = []
    maps: dict[str, Any] = {}

    def fail(reason: str, **extra: Any) -> dict[str, Any]:
        result: dict[str, Any] = {
            "ok": False,
            "reason": reason,
            "steps": steps,
            "maps": maps,
            "dry_run": dry_run,
        }
        result.update(extra)
        return result

    try:
        ctx = _collect_ctx()
    except GameWindowNotFound as exc:
        return fail("window_unavailable", message=str(exc))

    # --- Step 1: Close stale map if open, then ensure skill group 2 --------
    states = _collect_skills(ctx, with_search=False)
    if not states.get("ok"):
        img, rgb = _collect_grab(ctx)
        if _region_map_is_open(rgb, ctx["width"], ctx["height"]):
            closed = _collect_close_region_map(ctx)
            steps.append({"step": "close_stale_region_map", **closed})
            if closed.get("ok"):
                states = _collect_skills(ctx, with_search=False)
        elif _collect_map_is_open_fast(img, rgb, ctx["width"], ctx["height"]):
            closed = _collect_close_map_fast(ctx)
            steps.append({"step": "close_stale_map", **closed})
            if closed.get("ok"):
                states = _collect_skills(ctx, with_search=False)
    if not states.get("ok"):
        return fail(
            states.get("reason") or "skill_bar_not_visible",
            message="The field skill bar is not on screen; capture the screen first.",
        )

    if states["selected_group"] != COLLECT_GROUP:
        steps.append({
            "step": "check_group",
            "anchor_group": states["selected_group"],
            "labels": _collect_group_labels(ctx),
        })
        if dry_run:
            return fail("dry_run", plan="confirm skill group 2 first")
        states = _collect_ensure_group(ctx)
        steps[-1].update({
            "ok": states.get("ok"),
            "group": states.get("selected_group"),
            "source": states.get("group_source"),
            "switched": states.get("group_switched"),
        })
        if not states.get("ok"):
            return fail(
                states.get("reason") or "group_not_switched",
                group=states.get("selected_group"),
            )

    # --- Step 2: Check on_pad; if off pad, use M-map 3-branch recovery -----
    steps.append({"step": "teleport_state", "on_pad": states.get("on_pad")})
    if dry_run:
        return {
            "ok": True,
            "reason": "dry_run",
            "steps": steps,
            "maps": maps,
            "on_pad": bool(states.get("on_pad")),
            "dry_run": True,
            "plan": [
                "ensure skill group 2",
                "if off pad: open M map -> safe/hunting autowalk to teleport icon, or normal battle cast slot 5",
                "page 1 safe town (non-inn): 探查 (slot 1) + 吸收 (slot 2)",
                "next red battle page (战斗Ⅰ): travel -> 吸收 / 召集 / 制服",
                "next red battle page (战斗Ⅱ): travel -> 吸收 / 召集 / 制服",
                "return to page 1 safe town",
            ],
        }

    opened: dict[str, Any] | None = None
    if states.get("on_pad"):
        opened = _collect_open_map_fast(ctx)
    else:
        rec = _collect_reach_pad_off_circle(ctx, deadline)
        steps.append({
            "step": "off_pad_recovery",
            "ok": rec.get("ok"),
            "reason": rec.get("reason"),
            "route": rec.get("route"),
            "region_map": rec.get("region_map"),
        })
        if not rec.get("ok"):
            return fail(rec.get("reason") or "off_pad_recovery_failed", recovery=rec)
        if rec.get("map_open"):
            opened = _collect_page_fast(ctx)
            opened["ok"] = bool(opened.get("open"))
        else:
            opened = _collect_open_map_fast(ctx)

    if not opened or not opened.get("ok"):
        return fail((opened or {}).get("reason") or "map_not_opened", map_state=opened)
    steps.append({
        "step": "open_map",
        "page_index": opened.get("page_index"),
        "page_count": opened.get("page_count"),
        "page_kind": opened.get("page_kind"),
    })

    # --- Step 3: Reach Page 1 safe town (non-inn verified) -----------------
    town_turn = _collect_goto_town_fast(ctx, opened)
    if not town_turn.get("ok"):
        return fail(town_turn.get("reason") or "safe_page_not_found", page=town_turn.get("page"))
    town_page = town_turn["page"]
    town_label = town_page.get("page_label") or "safe_town"
    already_in_town = (town_turn.get("steps", 1) == 0) and not town_page.get("markers")
    if already_in_town:
        closed = _collect_close_map_fast(ctx)
        steps.append({"step": "close_map", **closed})
        if not closed.get("ok"):
            return fail(closed.get("reason") or "map_not_closed")
    else:
        go = _collect_travel_page_fast(ctx, town_page)
        steps.append({
            "step": "travel_town",
            "ok": go.get("ok"),
            "reason": go.get("reason"),
            "via": go.get("via"),
            "on_pad": go.get("on_pad"),
        })
        if not go.get("ok"):
            return fail(go.get("reason") or "town_travel_failed", travel=go)

    # --- Step 4: Collect safe town (探查 + 吸收) ---------------------------
    search = _collect_ensure_search(ctx)
    steps.append({"step": "search_town", **search})
    if not search.get("ok"):
        return fail(search.get("reason") or "search_not_on", search=search)
    states = _collect_skills(ctx, with_search=False)
    if not states.get("ok"):
        return fail(states.get("reason") or "skill_bar_not_visible")
    maps["town"] = {
        "page_label": town_label,
        "skills": [_collect_press(ctx, states, COLLECT_SLOT_ABSORB)],
    }
    steps.append({"step": "absorb_town", **maps["town"]["skills"][0]})

    # --- Step 5 & 6: Battle I and Battle II (1 ms red-prefix turns) --------
    for name in ("battle1", "battle2"):
        if time.monotonic() > deadline:
            return fail("timeout", stage=name)
        settle = _collect_settle_on_pad(ctx)
        if settle.get("walked"):
            steps.append({"step": "walk_onto_circle", "stage": name, **settle})
        if not settle["on_pad"]:
            return fail("not_on_teleport_circle", stage=name, settle=settle)
        opened = _collect_open_map_fast(ctx)
        if not opened.get("ok"):
            return fail(opened.get("reason") or "map_not_opened", stage=name, map_state=opened)
        turned = _collect_goto_next_battle_fast(ctx, opened)
        if not turned.get("ok"):
            return fail(turned.get("reason") or "battle_page_not_found", stage=name, page=turned.get("page"))
        page = turned["page"]
        steps.append({
            "step": "map_page",
            "stage": name,
            "page_index": page["page_index"],
            "page_kind": page["page_kind"],
            "markers": len(page["markers"]),
            "turns": turned.get("steps"),
        })
        go = _collect_travel_page_fast(ctx, page)
        steps.append({
            "step": "travel",
            "stage": name,
            "ok": go.get("ok"),
            "reason": go.get("reason"),
            "on_pad": go.get("on_pad"),
        })
        if not go.get("ok"):
            return fail(go.get("reason") or "travel_failed", stage=name, travel=go)
        search = _collect_ensure_search(ctx)
        steps.append({"step": f"search_{name}", **search})
        if not search.get("ok"):
            return fail(search.get("reason") or "search_not_on", stage=name, search=search)
        results = []
        for slot in (COLLECT_SLOT_ABSORB, COLLECT_SLOT_SUMMON, COLLECT_SLOT_SUBDUE):
            states = _collect_skills(ctx, with_search=False)
            if not states.get("ok"):
                return fail(states.get("reason") or "skill_bar_not_visible", stage=name)
            result = _collect_press(ctx, states, slot)
            results.append(result)
            steps.append({"step": f"skill_{slot}", "stage": name, **result})
        maps[name] = {"page_index": page["page_index"], "skills": results}

    # --- Step 7: Return to Page 1 safe town --------------------------------
    if time.monotonic() > deadline:
        return fail("timeout", stage="return")
    settle_ret = _collect_settle_on_pad(ctx)
    if settle_ret.get("walked"):
        steps.append({"step": "walk_onto_circle", "stage": "return_open", **settle_ret})
    if not settle_ret["on_pad"]:
        return fail("not_on_teleport_circle", stage="return")
    opened = _collect_open_map_fast(ctx)
    if not opened.get("ok"):
        return fail(opened.get("reason") or "map_not_opened", stage="return", map_state=opened)
    ret_turn = _collect_goto_town_fast(ctx, opened)
    if not ret_turn.get("ok"):
        return fail(ret_turn.get("reason") or "safe_page_not_found", stage="return")
    go = _collect_travel_page_fast(ctx, ret_turn["page"])
    steps.append({
        "step": "travel_town",
        "stage": "return",
        "ok": go.get("ok"),
        "reason": go.get("reason"),
        "via": go.get("via"),
        "on_pad": go.get("on_pad"),
    })
    if not go.get("ok"):
        return fail(go.get("reason") or "town_travel_failed", stage="return", travel=go)
    settle = _collect_settle_on_pad(ctx)
    if settle.get("walked"):
        steps.append({"step": "walk_onto_circle", "stage": "return", **settle})
    on_pad = settle["on_pad"]
    if not on_pad:
        return fail("town_not_on_circle", stage="return", settle=settle)

    all_skill_results = [
        entry
        for m_info in maps.values()
        for entry in (m_info.get("skills") or [])
    ]
    used_count = sum(1 for s in all_skill_results if s.get("used"))
    skipped_dark_count = sum(
        1 for s in all_skill_results
        if not s.get("pressed") and s.get("state") == "dark"
    )
    absorb_summon_used = sum(
        1 for s in all_skill_results
        if s.get("used") and s.get("slot") in (COLLECT_SLOT_ABSORB, COLLECT_SLOT_SUMMON)
    )
    if used_count == 0:
        done_reason = "already_collected"
        done_msg = (
            "All collection slots (吸收/召集/制服) were already dark across town, "
            "battle I and battle II — nothing was consumed."
        )
    elif absorb_summon_used == 0:
        done_reason = "weekly_already_collected"
        done_msg = (
            "All weekly 吸收/召集 slots were already dark (cassette already collected "
            "this week); only daily slots were used."
        )
    else:
        done_reason = "collect_complete"
        done_msg = (
            "Collected the safe town, battle I and battle II, then travelled back "
            "to the safe town's circle."
        )

    return {
        "ok": True,
        "reason": done_reason,
        "used_count": used_count,
        "skipped_dark_count": skipped_dark_count,
        "absorb_summon_used": absorb_summon_used,
        "steps": steps,
        "maps": maps,
        "on_pad": on_pad,
        "dry_run": False,
        "message": done_msg,
    }


# ---------------------------------------------------------------------------
# Game-agnostic screen primitives: bounded waits, press-and-confirm, guarded
# actions, stable-frame checks and OCR regions. Implementation in screen_ops.py
# (no game text, no templates, no second OCR stack). Design ideas reimplemented
# from YES-BD2's press_confirm.py / wait_limits.py / ocr_reread.py, not copied.
# ---------------------------------------------------------------------------


def _screen_open() -> dict[str, Any]:
    hwnd, _pid = _find_game_window()
    _focus_game(hwnd)
    left, top, width, height = _client_bounds(hwnd)
    return {"hwnd": hwnd, "left": left, "top": top, "width": width, "height": height}


def _screen_grab(ctx: dict[str, Any]):
    return _grab_client(
        ctx["left"], ctx["top"], ctx["width"], ctx["height"], hwnd=ctx.get("hwnd")
    )


def _screen_point(ctx: dict[str, Any], x: float, y: float) -> tuple[int, int]:
    if not (0 <= x < ctx["width"] and 0 <= y < ctx["height"]):
        raise ValueError(
            f"Point ({x}, {y}) is outside the client area ({ctx['width']}x{ctx['height']})."
        )
    return ctx["left"] + int(round(x)), ctx["top"] + int(round(y))


def _screen_act(ctx: dict[str, Any], action: dict[str, Any]) -> None:
    kind = action["kind"]
    if kind == "click":
        px, py = _screen_point(ctx, action["x"], action["y"])
        win_input.click(px, py)
    elif kind == "key":
        win_input.press_key(action["key"])
    elif kind == "drag":
        x1, y1 = _screen_point(ctx, action["x1"], action["y1"])
        x2, y2 = _screen_point(ctx, action["x2"], action["y2"])
        win_input.drag(x1, y1, x2, y2, duration=float(action.get("duration", 0.6)))
    else:
        raise ValueError(f"unsupported action {kind!r}")


def _screen_evaluator(ctx: dict[str, Any]) -> screen_ops.Evaluator:
    return screen_ops.Evaluator(
        grab=lambda: _screen_grab(ctx),
        ocr_fn=_cassette_ocr,
        width=ctx["width"],
        height=ctx["height"],
        template_fn=_TEMPLATES.match,
        skip_unchanged_ocr=True,
        on_ocr_skip=fast_vision.PERF.record_ocr_skip,
    )


def _screen_unavailable(exc: Exception) -> dict[str, Any]:
    return {"ok": False, "reason": "window_unavailable", "message": str(exc)}


def _screen_bad(exc: Exception) -> dict[str, Any]:
    return {"ok": False, "reason": "invalid_arguments", "message": str(exc)}


@mcp.tool()
def press_and_confirm_bd2(
    action: dict[str, Any],
    confirm: dict[str, Any],
    still: dict[str, Any] | None = None,
    timeout: float = 3.0,
    retry_after: float = 1.5,
    retries: int = 1,
    poll: float = 0.25,
) -> dict[str, Any]:
    """Press a control and count it only once the screen confirms it worked.

    action is {"kind":"click","x":..,"y":..}, {"kind":"key","key":"f"} or a
    drag. A second press happens at most once and ONLY while the screen still
    looks like it did before the first press, so a late success is never
    consumed twice. Use retries=0 for actions that spend a resource.
    Reason: confirmed / confirmed-after-retry / late / moved-on / not-confirmed.
    Conditions are declarative objects, never callbacks. Kinds: always,
    screen_changed, screen_unchanged, ocr_contains, ocr_not_contains,
    screen_dark, screen_bright. Field names are documented in SKILL.md.
    """
    try:
        parsed = screen_ops.parse_action(action)
        screen_ops.validate_condition(confirm)
        if still is not None:
            screen_ops.validate_condition(still)
    except ValueError as exc:
        return _screen_bad(exc)
    try:
        ctx = _screen_open()
    except (GameWindowNotFound, RuntimeError) as exc:
        return _screen_unavailable(exc)
    ev = _screen_evaluator(ctx)
    try:
        result = screen_ops.run_press_and_confirm(
            ev=ev,
            act=lambda item: _screen_act(ctx, item),
            action=parsed,
            confirm=confirm,
            still=still,
            timeout=timeout,
            retry_after=retry_after,
            retries=retries,
            poll=poll,
        )
    except (ValueError, RuntimeError) as exc:
        return _screen_bad(exc)
    result["ok"] = bool(result["confirmed"])
    result["client_size"] = {"width": int(ctx["width"]), "height": int(ctx["height"])}
    return result


@mcp.tool()
def wait_for_bd2_screen(
    condition: dict[str, Any],
    timeout: float = 10.0,
    budget: str = "stuck",
    poll: float = 0.25,
) -> dict[str, Any]:
    """Wait locally for a screen condition under a bounded time budget.

    budget='stuck' (10s cap) is for a cue that never shows or a dead press;
    'changed_load' (20s) after a press changed the screen and the game loads;
    'loading' (45s) while the screen keeps moving on its own. A still screen
    for 10s is reported as `stuck`, a moving one as `timeout`.
    Conditions are declarative objects, never callbacks. Kinds: always,
    screen_changed, screen_unchanged, ocr_contains, ocr_not_contains,
    screen_dark, screen_bright. Field names are documented in SKILL.md.
    """
    try:
        screen_ops.validate_condition(condition)
    except ValueError as exc:
        return _screen_bad(exc)
    try:
        ctx = _screen_open()
    except (GameWindowNotFound, RuntimeError) as exc:
        return _screen_unavailable(exc)
    ev = _screen_evaluator(ctx)
    try:
        result = screen_ops.run_wait_for_screen(
            ev=ev, condition=condition, timeout=timeout, budget=budget, poll=poll
        )
    except (ValueError, RuntimeError) as exc:
        return _screen_bad(exc)
    result["client_size"] = {"width": int(ctx["width"]), "height": int(ctx["height"])}
    return result


@mcp.tool()
def wait_until_stable_bd2(
    condition: dict[str, Any],
    hits: int = 2,
    timeout: float = 10.0,
    poll: float = 0.25,
    reject_cycle: bool = True,
) -> dict[str, Any]:
    """Require N consecutive agreeing frames before treating a cue as real.

    Any disagreeing frame resets the streak. With reject_cycle=true, a pager
    whose last two readings repeat in the same order is reported as `cycled`
    instead of being mistaken for a stable page. Reason: stable / cycled /
    timeout. No screenshot is returned.
    Conditions are declarative objects, never callbacks. Kinds: always,
    screen_changed, screen_unchanged, ocr_contains, ocr_not_contains,
    screen_dark, screen_bright. Field names are documented in SKILL.md.
    """
    try:
        screen_ops.validate_condition(condition)
    except ValueError as exc:
        return _screen_bad(exc)
    try:
        ctx = _screen_open()
    except (GameWindowNotFound, RuntimeError) as exc:
        return _screen_unavailable(exc)
    ev = _screen_evaluator(ctx)
    try:
        result = screen_ops.run_wait_until_stable(
            ev=ev, condition=condition, hits=hits, timeout=timeout,
            poll=poll, reject_cycle=reject_cycle,
        )
    except (ValueError, RuntimeError) as exc:
        return _screen_bad(exc)
    result["client_size"] = {"width": int(ctx["width"]), "height": int(ctx["height"])}
    return result


@mcp.tool()
def guard_bd2_action(
    guard: dict[str, Any] | list[dict[str, Any]],
    action: dict[str, Any],
    dry_run: bool = False,
    confirm: dict[str, Any] | None = None,
    timeout: float = 3.0,
    poll: float = 0.25,
) -> dict[str, Any]:
    """Verify screen identity BEFORE an action with side effects.

    Every guard condition must match on the current frame or no input is sent
    (reason 'guard_failed', with the failing index). dry_run=True reports the
    verdict only. An optional confirm condition is awaited after the action;
    when it never confirms, ok=false with reason 'clicked_not_confirmed'.
    Conditions are declarative objects, never callbacks. Kinds: always,
    screen_changed, screen_unchanged, ocr_contains, ocr_not_contains,
    screen_dark, screen_bright. Field names are documented in SKILL.md.
    """
    try:
        parsed = screen_ops.parse_action(action)
    except ValueError as exc:
        return _screen_bad(exc)
    try:
        ctx = _screen_open()
    except (GameWindowNotFound, RuntimeError) as exc:
        return _screen_unavailable(exc)
    ev = _screen_evaluator(ctx)
    try:
        result = screen_ops.run_guard_action(
            ev=ev,
            act=lambda item: _screen_act(ctx, item),
            guard=guard,
            action=parsed,
            dry_run=dry_run,
            confirm=confirm,
            timeout=timeout,
            poll=poll,
        )
    except (ValueError, RuntimeError) as exc:
        return _screen_bad(exc)
    result["client_size"] = {"width": int(ctx["width"]), "height": int(ctx["height"])}
    return result


@mcp.tool()
def ocr_bd2_region(
    roi: list[float] | None = None,
    relative: bool = False,
    texts: list[str] | None = None,
    match: str = "contains",
    exclude: list[str] | None = None,
    scale: float = 1.0,
    border: int = 0,
    min_score: float = 0.6,
    click_text: str | None = None,
    dry_run: bool = True,
    rec_only: bool = False,
) -> dict[str, Any]:
    """Read text in a region (or the whole client) and optionally click a match.

    Boxes and centres are client-relative and can be passed to click_bd2.
    scale (2.0/3.0) plus border re-read a small crop enlarged with a padded
    edge. Set rec_only=True on a tight single-line crop (counts, badges, short
    labels) to skip text detection (~8 ms instead of ~120 ms). match='exact'
    avoids substring hits; 'best' prefers an exact hit and marks an
    approximation; exclude drops boxes containing a confusing longer word.
    Reading has no side effect. Clicking needs click_text AND dry_run=False,
    and refuses an ambiguous match (reason 'ambiguous_match').
    """
    try:
        ctx = _screen_open()
    except (GameWindowNotFound, RuntimeError) as exc:
        return _screen_unavailable(exc)
    try:
        region = screen_ops.resolve_roi(roi, ctx["width"], ctx["height"], relative)
        frame = _screen_grab(ctx)
        crop, origin = screen_ops.crop_frame(frame, region)
        boxes = _cassette_ocr(
            crop,
            origin=origin,
            scale=screen_ops.clamp_number(scale, 1.0, 4.0, default=1.0),
            border=int(screen_ops.clamp_number(border, 0, 64, default=0)),
            rec_only=bool(rec_only),
        ) or []
        matches = screen_ops.match_boxes(
            boxes,
            texts or [],
            match=match,
            exclude=exclude,
            min_score=screen_ops.clamp_number(min_score, 0.0, 1.0, default=0.6),
        )
    except (ValueError, RuntimeError) as exc:
        return _screen_bad(exc)
    except Exception as exc:  # OCR backend failures must not crash the server
        return {"ok": False, "reason": "ocr_failed", "message": str(exc)}

    light_boxes = [
        {
            "text": str(box.get("text") or box.get("raw") or ""),
            "score": round(float(box.get("score", 0.0)), 3),
            "cx": round(float(box.get("cx", 0.0)), 1),
            "cy": round(float(box.get("cy", 0.0)), 1),
        }
        for box in boxes[:40]
    ]
    reason = "ok"
    clicked = False
    click_point = None
    if click_text:
        key = screen_ops.normalise_text(click_text)
        candidates = [item for item in matches if item["key"] == key]
        if not candidates:
            reason = "no_match"
        elif len(candidates) > 1:
            reason = "ambiguous_match"
        else:
            click_point = {"x": candidates[0]["cx"], "y": candidates[0]["cy"]}
            if dry_run:
                reason = "dry_run_match"
            else:
                try:
                    _screen_act(ctx, {"kind": "click", "x": click_point["x"], "y": click_point["y"]})
                except ValueError as exc:
                    return _screen_bad(exc)
                clicked = True
                reason = "clicked"
    return {
        "ok": reason not in ("no_match", "ambiguous_match"),
        "reason": reason,
        "box_count": int(len(boxes)),
        "match_count": int(len(matches)),
        "boxes": light_boxes,
        "boxes_truncated": bool(len(boxes) > 40),
        "matches": matches,
        "clicked": bool(clicked),
        "click_point": click_point,
        "roi": list(region),
        "client_size": {"width": int(ctx["width"]), "height": int(ctx["height"])},
    }


# ---------------------------------------------------------------------------
# WASD stage-walk tools
#
# Ideas and reference constants reimplemented (not copied) from YES-BD2
# stage_walk.py (GPL-3.0).  Pure logic lives in stage_walk_ops.py;
# these tools wire it to pyautogui and the MCP server.
# ---------------------------------------------------------------------------

_WALK_ALLOWED_KEYS = {"w", "a", "s", "d"}


def _hold_keys_in_window(hwnd: int, ctx: dict, keys: list[str], seconds: float) -> bool:
    """Hold WASD using scan-code SendInput; delivery is not proof of movement."""
    unique_keys = list(dict.fromkeys(str(k).strip().lower() for k in keys))
    if not unique_keys or any(key not in _WALK_ALLOWED_KEYS for key in unique_keys):
        raise ValueError("Only WASD scan-code input is supported.")
    _focus_game(hwnd)
    win_input.hold_keys(
        unique_keys,
        seconds,
        check_focus=lambda: win32gui.GetForegroundWindow() == hwnd,
    )
    return True


@mcp.tool()
def hold_keys_bd2(keys: list[str], seconds: float) -> dict[str, Any]:
    """Hold one or two WASD keys simultaneously for the given duration.

    Use this to move the character while in the PVP hub or any field scene.
    keys: list of keys to hold, e.g. ["w"] or ["w", "d"] (diagonal walk).
    seconds: how long to hold, between 0.04 and 2.0.
    Returns: {"held": true, "keys": [...], "seconds": ...}
    """
    normed = [k.strip().lower() for k in (keys or [])]
    if not normed:
        raise ValueError("keys must be a non-empty list.")
    if len(normed) > 2:
        raise ValueError("At most 2 keys can be held at once.")
    for k in normed:
        if k not in _WALK_ALLOWED_KEYS:
            raise ValueError(f"Key {k!r} is not allowed; use w/a/s/d only.")
    if not (0.04 <= seconds <= 2.0):
        raise ValueError("seconds must be between 0.04 and 2.0.")
    hwnd, _pid = _find_game_window()
    ctx = {"left": 0, "top": 0, "width": 1, "height": 1}  # not used for keys
    _hold_keys_in_window(hwnd, ctx, normed, seconds)
    return {"held": True, "keys": normed, "seconds": round(seconds, 3)}


@mcp.tool()
def walk_to_pvp_stage(
    max_steps: int = 60,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Walk the character onto the PVP stage using the minimap + WASD loop.

    Each iteration:
      1. Click the minimap (top-left) to expand it.
      2. Screenshot and read the red ✕ stage marker direction.
      3. Click the minimap again to close it.
      4. Hold WASD toward the stage for a calibrated duration.
      5. Check for the pre-battle screen (OCR "自动战斗").

    max_steps: max WASD walk iterations (default 60).
    timeout:   wall-clock cap in seconds (default 120).

    Returns:
      ok          – true when the pre-battle screen appeared.
      reason      – pre_battle / stage_not_found / minimap_unreadable /
                    max_steps / timeout / window_unavailable.
      steps_taken – WASD iterations executed.
      history     – per-step diagnostic log.
    """
    try:
        import stage_walk_ops as _swo
    except ImportError:
        import sys as _sys
        _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import stage_walk_ops as _swo  # type: ignore

    import numpy as _np

    try:
        hwnd, _pid = _find_game_window()
    except GameWindowNotFound as exc:
        return {"ok": False, "reason": "window_unavailable", "message": str(exc)}

    _focus_game(hwnd)
    left, top, width, height = _client_bounds(hwnd)
    deadline = time.monotonic() + max(10.0, float(timeout))

    # Minimap click point: top-left corner of the client, scaled from
    # the 1920×1080 reference centre (207, 185).
    mm_cx = round(207 * width / 1920)
    mm_cy = round(185 * height / 1080)
    # Back (<) button in the top-left of the expanded map screen.
    # 1920×1080 reference: approximately (75, 42).
    back_cx = round(75 * width / 1920)
    back_cy = round(42 * height / 1080)

    history: list[str] = []

    def grab():
        return _grab_client(left, top, width, height, hwnd=hwnd)

    def pre_battle_visible() -> bool:
        if time.monotonic() >= deadline:
            return False
        try:
            img = grab()
            roi_x = round(width * 0.75)
            roi_y = round(height * 0.60)
            crop = img.crop((roi_x, roi_y, width, height))
            boxes = _cassette_ocr(crop, origin=(roi_x, roi_y))
            for box in boxes:
                if "自动战斗" in box["text"] or box["text"] in ("自动",):
                    return True
        except Exception:
            pass
        return False

    # Walk-step duration: how many seconds to hold each key per unit.
    # We scale by distance on the minimap later; this is the base per step.
    STEP_SECONDS = 0.6
    # After this many consecutive no-reads from minimap, give up.
    MAX_MINIMAP_MISS = 5
    minimap_miss = 0

    for step_index in range(1, max_steps + 1):
        if time.monotonic() >= deadline:
            history.append(f"{step_index}:timeout")
            return {
                "ok": False, "reason": "timeout",
                "steps_taken": step_index, "history": history[-30:],
            }

        if pre_battle_visible():
            history.append(f"{step_index}:pre_battle")
            return {"ok": True, "reason": "pre_battle",
                    "steps_taken": step_index, "history": history[-30:]}

        # 1. Open minimap by clicking on it.
        _focus_game(hwnd)
        win_input.click(left + mm_cx, top + mm_cy)
        time.sleep(0.5)   # wait for expand animation

        # 2. Screenshot with minimap open.
        img = grab()
        frame = _np.asarray(img.convert("RGB"))

        # 3. Read direction toward stage.
        direction = _swo.find_minimap_direction(frame)

        # 4. Close expanded map by pressing the back (<) button top-left.
        win_input.click(left + back_cx, top + back_cy)
        time.sleep(0.4)

        if direction is None:
            minimap_miss += 1
            history.append(f"{step_index}:minimap_no_stage({minimap_miss})")
            if minimap_miss >= MAX_MINIMAP_MISS:
                return {"ok": False, "reason": "stage_not_found",
                        "steps_taken": step_index, "history": history[-30:]}
            continue
        minimap_miss = 0

        dx, dy = direction
        if dx == 0.0 and dy == 0.0:
            # Already on the stage — nudge and check pre-battle.
            history.append(f"{step_index}:minimap_arrived,nudging")
            for nk, ns in _swo.NUDGE_SEQUENCE:
                if pre_battle_visible():
                    return {"ok": True, "reason": "pre_battle",
                            "steps_taken": step_index, "history": history[-30:]}
                _focus_game(hwnd)
                _hold_keys_in_window(hwnd, {}, [nk], ns)
                time.sleep(0.5)
            if pre_battle_visible():
                return {"ok": True, "reason": "pre_battle",
                        "steps_taken": step_index, "history": history[-30:]}
            continue

        # 5. Convert direction to WASD keys.
        keys: list[str] = []
        if dx < -0.2:
            keys.append("a")
        elif dx > 0.2:
            keys.append("d")
        if dy < -0.2:
            keys.append("w")
        elif dy > 0.2:
            keys.append("s")
        if not keys:
            keys = ["s"]  # fallback

        history.append(f"{step_index}:dir({dx:.2f},{dy:.2f})→keys{keys}x{STEP_SECONDS}s")

        # 6. Walk.
        _focus_game(hwnd)
        _hold_keys_in_window(hwnd, {}, keys, STEP_SECONDS)
        time.sleep(0.3)

    return {"ok": False, "reason": "max_steps",
            "steps_taken": max_steps, "history": history[-30:]}

@mcp.tool()
def open_pvp_auto_settings_bd2(timeout: float = 180.0, dry_run: bool = False) -> dict[str, Any]:
    """Reach the Mirror Wars auto-battle settings in ONE local call.

    Starting points: front/home, game-card collection, Mirror Wars tavern,
    pre-battle screen, or the settings dialog itself (idempotent). Recognises
    each page by OCR text, opens the collection from the cartridge thumbnail,
    clicks the 镜中之战 cover, confirms the tavern, holds A 0.3 s then S 0.3 s
    in the same local call, confirms the pre-battle screen and clicks the
    auto-battle gear. Stops at the settings dialog: never changes options,
    never clicks BATTLE / 战斗开始, never runs the daily battles.

    Unknown pages and loading screens are waited out under a bounded budget;
    one-shot actions are never retried. timeout is clamped to 30..300 s.
    dry_run only reports what the current screen is (no input is sent).
    """
    try:
        import pvp_auto_entry as entry
    except ImportError:  # server started from a different working directory
        import sys as _sys
        _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import pvp_auto_entry as entry

    try:
        _find_game_window()
    except (GameWindowNotFound, RuntimeError) as exc:
        return _screen_unavailable(exc)

    missing_label = {"count": 0}

    def observe() -> dict[str, Any]:
        ctx = _screen_open()
        frame = _screen_grab(ctx)
        w, h = frame.size
        top_end = round(0.17 * h)
        bot_start = round(0.86 * h)
        top = _cassette_ocr(frame.crop((0, 0, w, top_end)))
        bottom = _cassette_ocr(
            frame.crop((0, bot_start, w, round(0.97 * h))), origin=(0, bot_start)
        )
        cheap = [box["raw"] for box in top + bottom]
        page = entry.classify(cheap)
        if page == "pre_battle":
            # The dialog is drawn over the pre-battle screen; only the centre
            # crop contains the labels that distinguish them.
            x0, y0 = round(0.28 * w), round(0.23 * h)
            x1, y1 = round(0.72 * w), round(0.81 * h)
            centre = _cassette_ocr(frame.crop((x0, y0, x1, y1)), origin=(x0, y0))
            page = entry.classify(cheap + [box["raw"] for box in centre])
        notice_boxes: list[dict[str, Any]] = []
        if page == "unknown":
            # Check for season settlement / rank-change entry interruptions.
            nx0, ny0 = round(0.15 * w), round(0.15 * h)
            nx1, ny1 = round(0.85 * w), round(0.98 * h)
            notice_boxes = _cassette_ocr(
                frame.crop((nx0, ny0, nx1, ny1)), origin=(nx0, ny0)
            ) or []
            page = entry.classify(cheap + [box["raw"] for box in notice_boxes])

        obs: dict[str, Any] = {"page": page, "client_size": [w, h]}
        if page == "home":
            obs["action"] = {"kind": "click", "tag": "open_collection",
                             "x": 0.882, "y": 0.872}
        elif page == "pvp_notice":
            confirm_hits = [
                box for box in (notice_boxes + bottom)
                if entry.norm(box.get("raw", "")) in ("确认", "关闭")
            ]
            if confirm_hits:
                # Pick the lowest confirm/close button on the overlay.
                btn = max(confirm_hits, key=lambda b: float(b["cy"]))
                obs["action"] = {
                    "kind": "click",
                    "tag": "dismiss_pvp_notice",
                    "x": round(float(btn["cx"]) / w, 4),
                    "y": round(float(btn["cy"]) / h, 4),
                }
            else:
                obs["action"] = {
                    "kind": "wait",
                    "reason": "pvp_notice_no_confirm_button",
                }
        elif page == "tavern":
            obs["action"] = {"kind": "hold_a_s", "tag": "walk_to_pre_battle"}
        elif page == "pre_battle":
            obs["action"] = {"kind": "click", "tag": "open_auto_settings",
                             "x": 0.793, "y": 0.896}
        elif page == "collection":
            shelf = _cassette_parse_page(frame)
            headers = shelf["headers"]
            obs["visible_sections"] = sorted(headers)
            if 3 not in headers:
                direction = "down" if headers and 3 < min(headers) else "up"
                obs["action"] = {"kind": "drag", "tag": "drag_shelf",
                                 "direction": direction, "row_y": 0.5}
            else:
                hy = headers[3]["y_middle"] / h
                if not (0.20 <= hy <= 0.48):
                    obs["action"] = {"kind": "drag", "tag": "drag_shelf",
                                     "direction": "down" if hy < 0.20 else "up",
                                     "row_y": 0.5}
                else:
                    y0, y1 = round((hy + 0.10) * h), min(h, round((hy + 0.28) * h))
                    band = _cassette_ocr(frame.crop((0, y0, w, y1)), origin=(0, y0))
                    hits = [box for box in band if "镜中之战" in box["raw"]]
                    if len(hits) == 1:
                        missing_label["count"] = 0
                        box = hits[0]
                        obs["action"] = {"kind": "click", "tag": "enter_mirror_wars",
                                         "x": box["cx"] / w,
                                         "y": box["cy"] / h - 0.10}
                    else:
                        # One unread is usually OCR jitter; only scroll the row
                        # after two consecutive misses.
                        missing_label["count"] += 1
                        if missing_label["count"] >= 2:
                            obs["action"] = {"kind": "drag", "tag": "drag_row",
                                             "direction": "right", "row_y": hy + 0.15}
                        else:
                            obs["action"] = {"kind": "wait",
                                             "reason": "mirror_wars_label_not_visible"}
        else:
            obs["action"] = {"kind": "wait", "reason": "unrecognized_page"}
        return obs

    def act(action: dict[str, Any]) -> None:
        ctx = _screen_open()
        w, h = ctx["width"], ctx["height"]
        kind = action["kind"]
        if kind == "click":
            _screen_act(ctx, {"kind": "click",
                              "x": round(action["x"] * w),
                              "y": round(action["y"] * h)})
        elif kind == "drag":
            ry = action.get("row_y", 0.5) * h
            direction = action["direction"]
            if direction == "right":
                points = (0.13 * w, ry, 0.86 * w, ry)
            elif direction == "down":
                points = (0.60 * w, 0.23 * h, 0.60 * w, 0.65 * h)
            else:
                points = (0.60 * w, 0.78 * h, 0.60 * w, 0.25 * h)
            _cassette_drag(ctx["left"], ctx["top"], *points)
        elif kind == "hold_a_s":
            # Re-verify the tavern immediately before sending any WASD.
            check = _screen_open()
            frame = _screen_grab(check)
            cw, ch = frame.size
            top_end = round(0.17 * ch)
            bot_start = round(0.86 * ch)
            top = _cassette_ocr(frame.crop((0, 0, cw, top_end)))
            bottom = _cassette_ocr(
                frame.crop((0, bot_start, cw, round(0.97 * ch))),
                origin=(0, bot_start),
            )
            if entry.classify([box["raw"] for box in top + bottom]) != "tavern":
                raise RuntimeError("tavern_not_confirmed_before_movement")
            hwnd, _pid = _find_game_window()
            _hold_keys_in_window(hwnd, check, ["a"], 0.3)
            _hold_keys_in_window(hwnd, check, ["s"], 0.3)
        else:
            raise ValueError(f"unsupported action {kind!r}")

    if dry_run:
        return {"ok": True, "reason": "dry_run", "observation": observe()}

    return entry.EntryFlow(observe, act, timeout=timeout).run()


# ---------------------------------------------------------------------------
# Daily guild visit (taught 2026-12-01)
#
# Pure decision logic lives in guild_daily.py; this tool only reads the screen
# and performs the two verified clicks (guild icon, then the back arrow).
# ---------------------------------------------------------------------------


@mcp.tool()
def daily_guild_checkin_bd2(timeout: float = 60.0, dry_run: bool = False) -> dict[str, Any]:
    """Do the daily guild visit in ONE local call.

    Recognises the front page and the guild page by OCR text, clicks the 公会
    icon on the front page (the game signs in automatically and mails the
    reward), then clicks the upper-left back arrow until the front page is
    confirmed. A sign-in reward presentation can consume the first back
    click, so the return is retried only while still on the guild page.

    Never claims the mail reward, never opens the guild shop, never joins or
    leaves the guild, and never touches any other button. Unknown pages are
    waited out under a bounded budget; timeout is clamped to 30..180 s.
    dry_run only reports the current page (no input is sent).
    """
    try:
        import guild_daily as flow
    except ImportError:  # server started from a different working directory
        import sys as _sys
        _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import guild_daily as flow

    try:
        _find_game_window()
    except (GameWindowNotFound, RuntimeError) as exc:
        return _screen_unavailable(exc)

    state = {"notice_seen": False, "notice_checked": False}

    def read_top(ctx: dict[str, Any]):
        frame = _screen_grab(ctx)
        w, h = frame.size
        boxes = _cassette_ocr(frame.crop((0, 0, w, round(0.22 * h)))) or []
        return frame, w, h, boxes

    def read_bands(ctx: dict[str, Any]):
        frame, w, h, top = read_top(ctx)
        y0 = round(0.86 * h)
        bottom = _cassette_ocr(
            frame.crop((0, y0, w, round(0.98 * h))), origin=(0, y0)
        ) or []
        return frame, w, h, top + bottom

    def observe() -> dict[str, Any]:
        ctx = _screen_open()
        frame, w, h, boxes = read_bands(ctx)
        page = flow.classify([box["raw"] for box in boxes])
        obs: dict[str, Any] = {"page": page, "client_size": [w, h]}
        if page == "front":
            # The 公会 label sits below its icon; derive the icon centre from
            # the current frame instead of a remembered pixel position.
            label = next(
                (box for box in boxes
                 if flow.norm(box.get("raw", "")) == flow.norm("公会")),
                None,
            )
            if label:
                x = float(label["cx"]) / w
                y = float(label["cy"]) / h - 0.043
            else:
                x, y = 0.1875, 0.1355
            obs["guild_icon"] = [round(x, 4), round(y, 4)]
            obs["action"] = {"kind": "click", "tag": "enter_guild", "x": x, "y": y}
        elif page == "guild":
            obs["action"] = {"kind": "click", "tag": "leave_guild",
                             "x": 0.090, "y": 0.047}
            if not state["notice_checked"]:
                state["notice_checked"] = True
                x0, y0 = round(0.35 * w), round(0.30 * h)
                x1, y1 = round(0.65 * w), round(0.75 * h)
                centre = _cassette_ocr(
                    frame.crop((x0, y0, x1, y1)), origin=(x0, y0)
                ) or []
                if flow.has_notice([box["raw"] for box in centre]):
                    state["notice_seen"] = True
        else:
            obs["action"] = {"kind": "wait", "reason": "unrecognized_page"}
        obs["checkin_notice_seen"] = state["notice_seen"]
        return obs

    def act(action: dict[str, Any]) -> dict[str, Any]:
        ctx = _screen_open()
        _frame, w, h, top = read_top(ctx)
        # The back arrow also exists on the front page, so re-read the top band
        # immediately before sending input. A stale verdict sends no click.
        current = flow.classify([box["raw"] for box in top])
        tag = action.get("tag")
        if tag == "enter_guild" and current != "front":
            return {"performed": False, "reason": "front_not_confirmed"}
        if tag == "leave_guild" and current != "guild":
            return {"performed": False, "reason": "guild_not_confirmed"}
        _screen_act(ctx, {"kind": "click",
                          "x": round(action["x"] * w),
                          "y": round(action["y"] * h)})
        return {"performed": True}

    if dry_run:
        return {"ok": True, "reason": "dry_run", "observation": observe()}

    return flow.GuildDailyFlow(observe, act, timeout=timeout).run()


# ---------------------------------------------------------------------------
# Least holy stone (taught 2026-12-05)
#
# front -> 快速狩猎 (upper right icon) -> 圣石洞穴 (4th tab in the left column)
# -> the upper-right corner lists five counts in a fixed order 火/水/风/光/暗.
# Pure decision logic in stone_least.py; this layer only OCRs, samples the gem
# colours and clicks.
# ---------------------------------------------------------------------------

# The counts column sits at the far right, below the 60/60 stamina row.
_STONE_NUM_REGION = (0.850, 0.065, 0.140, 0.215)
# 快速狩猎 label on the front page; its icon is about 0.043h above the label.
_STONE_HUNT_REGION = (0.860, 0.235, 0.110, 0.080)
_STONE_ICON_DY = 0.0434


def _stone_ocr(frame, region):
    w, h = frame.size
    x, y, rw, rh = region
    box = (round(x * w), round(y * h), round((x + rw) * w), round((y + rh) * h))
    return _cassette_ocr(frame.crop(box), origin=(box[0], box[1])) or []


def _stone_is_count(raw: str) -> bool:
    text = str(raw).replace(",", "").replace(" ", "")
    return len(text) >= 3 and text.isdigit()


def _stone_color(frame, num_box) -> str:
    """Classify the gem immediately left of a count.

    The gem column is a fixed offset left of the number (the counts are
    left-aligned in one table), so a fixed offset is steadier than hunting for
    the most saturated column: the number's own glow sits right next to it.
    """
    w, h = frame.size
    cy = (float(num_box["y"]) + float(num_box["y2"])) / 2.0
    cx = int(num_box["x"]) - round(0.0273 * w)
    half_x = max(4, round(0.006 * w))
    half_y = max(4, round(0.012 * h))
    xa = max(0, cx - half_x)
    xb = min(w, cx + half_x)
    ya = max(0, int(cy) - half_y)
    yb = min(h, int(cy) + half_y)
    if xb <= xa or yb <= ya:
        return "unknown"

    pixels = [frame.getpixel((x, y))[:3]
              for y in range(ya, yb, 2)
              for x in range(xa, xb, 2)]
    if not pixels:
        return "unknown"

    def mean(seq):
        n = len(seq)
        return (sum(p[0] for p in seq) / n,
                sum(p[1] for p in seq) / n,
                sum(p[2] for p in seq) / n)

    def classify(rgb):
        r, g, b = rgb
        mx, mn = max(rgb), min(rgb)
        sat = (mx - mn) / mx if mx else 0.0
        # 光 is a pale gem: low chroma but clearly brighter than the dark 暗 gem.
        if sat < 0.20 and mx >= 80:
            return "white"
        if b >= r and b >= g:
            if r > g * 1.05 and r > b * 0.55:
                return "purple"
            return "blue"
        if g >= r and g >= b:
            return "green"
        if r >= g and r >= b:
            return "red"
        return "unknown"

    overall = mean(pixels)
    strong = [p for p in pixels
              if max(p) >= 50 and (max(p) - min(p)) / max(p) >= 0.30]
    # A white gem has almost no saturated pixels; decide it from the full box.
    if classify(overall) == "white":
        return "white"
    return classify(mean(strong)) if len(strong) >= 12 else classify(overall)


def _stone_read(frame, w: int, h: int):
    boxes = [box for box in _stone_ocr(frame, _STONE_NUM_REGION)
             if _stone_is_count(box.get("raw", ""))]
    boxes.sort(key=lambda box: box["cy"])
    stones = []
    for index, box in enumerate(boxes[:5]):
        digits = "".join(ch for ch in str(box["raw"]) if ch.isdigit())
        color = _stone_color(frame, box)
        guessed = False
        if color == "unknown" and index < 5:
            # The HUD order is fixed, so an unreadable gem falls back to it.
            color = ("red", "blue", "green", "white", "purple")[index]
            guessed = True
        stones.append({
            "color": color,
            "count": int(digits) if digits else None,
            "y": round(float(box["cy"]), 1),
            "guessed": guessed,
        })
    return stones


@mcp.tool()
def find_least_stone_bd2(timeout: float = 120.0, dry_run: bool = False) -> dict[str, Any]:
    """Read the five holy-stone counts and report the smallest attribute.

    Walks front -> 快速狩猎 (upper-right icon) -> 圣石洞穴 (4th tab in the left
    column), then reads the upper-right column of five counts. The column order
    is fixed 火/水/风/光/暗, but every row's attribute is decided from its gem
    colour, so a reordered HUD cannot mislead. Colours map 红=火 蓝=水 绿=风
    白=光 紫=暗.

    Finishes ON the 圣石洞穴 page (no extra clicks) so a follow-up hunt can
    start from there. Never starts a hunt, never spends anything, and sends no
    input on unknown pages. timeout is clamped to 30..240 s; dry_run reports
    the current page only.
    """
    try:
        import stone_least as flow
    except ImportError:  # server started from a different working directory
        import sys as _sys
        _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import stone_least as flow

    try:
        _find_game_window()
    except (GameWindowNotFound, RuntimeError) as exc:
        return _screen_unavailable(exc)

    def read_left(ctx: dict[str, Any]):
        frame = _screen_grab(ctx)
        w, h = frame.size
        left = _cassette_ocr(
            frame.crop((0, 0, round(0.25 * w), round(0.50 * h)))
        ) or []
        return frame, w, h, left

    def observe() -> dict[str, Any]:
        ctx = _screen_open()
        frame, w, h, left = read_left(ctx)
        page = flow.classify(left, h)
        obs: dict[str, Any] = {"page": page, "client_size": [w, h]}
        if page == "front":
            label = next(
                (box for box in _stone_ocr(frame, _STONE_HUNT_REGION)
                 if flow.norm(box.get("raw", "")) == flow.norm("快速狩猎")),
                None,
            )
            if label:
                x = float(label["cx"]) / w
                y = float(label["cy"]) / h - _STONE_ICON_DY
            else:
                x, y = 0.921, 0.2324
            obs["hunt_icon"] = [round(x, 4), round(y, 4)]
            obs["action"] = {"kind": "click", "tag": "open_hunt", "x": x, "y": y}
        elif page == "hunt":
            tab = flow.find_tab(left, h)
            if tab:
                x, y = tab[0] / w, tab[1] / h
            else:
                x, y = 0.091, 0.431
            obs["stone_tab"] = [round(x, 4), round(y, 4)]
            obs["action"] = {"kind": "click", "tag": "open_stones", "x": x, "y": y}
        elif page == "stone":
            obs["stones"] = _stone_read(frame, w, h)
        else:
            obs["action"] = {"kind": "wait", "reason": "unrecognized_page"}
        return obs

    def act(action: dict[str, Any]) -> dict[str, Any]:
        ctx = _screen_open()
        _frame, w, h, left = read_left(ctx)
        # Re-read the page immediately before input so a stale verdict sends no click.
        current = flow.classify(left, h)
        tag = action.get("tag")
        if tag == "open_hunt" and current != "front":
            return {"performed": False, "reason": "front_not_confirmed"}
        if tag == "open_stones" and current != "hunt":
            return {"performed": False, "reason": "hunt_not_confirmed"}
        _screen_act(ctx, {"kind": "click",
                          "x": round(action["x"] * w),
                          "y": round(action["y"] * h)})
        return {"performed": True}

    if dry_run:
        return {"ok": True, "reason": "dry_run", "observation": observe()}

    return flow.StoneLeastFlow(observe, act, timeout=timeout).run()


# ---------------------------------------------------------------------------
# Daily settlement (taught 2026-12-05)
#
# front -> the 每日结算 icon (left column, second group) -> the settlement page
# lists 狩猎场 / 哥布林遗迹 / 史莱姆王国 / 圣石洞穴. 哥布林遗迹 and 圣石洞穴 are
# raised to MAX; the stone row is configured through the 圣石洞穴 设置 modal
# (difficulty always 极难, one cave per day = least remaining stones unless the
# caller names an attribute). Pure decision logic: settlement_daily.py.
# ---------------------------------------------------------------------------

_SETTLE_REGIONS = {
    # The front page's icon groups sit at different heights depending on the
    # scene, so this strip spans the whole left column instead of one band.
    "front": (0.02, 0.08, 0.24, 0.62),
    "left": (0.10, 0.08, 0.34, 0.46),
    "ctrl": (0.52, 0.10, 0.38, 0.44),
    "count": (0.655, 0.10, 0.10, 0.44),
    "onekey": (0.72, 0.92, 0.22, 0.06),
    "dialog_title": (0.30, 0.22, 0.40, 0.07),
    "dialog_list": (0.29, 0.36, 0.16, 0.34),
    "dialog_hud": (0.85, 0.06, 0.15, 0.21),
}
# Fixed spots inside the modal (client-relative, stable because it is centred).
_SETTLE_HARD_TAB = (0.6439, 0.3106)
_SETTLE_OK_BUTTON = (0.5586, 0.7537)
_SETTLE_RADIO_X = 0.313


def _settle_ocr(frame, name: str) -> list[dict[str, Any]]:
    w, h = frame.size
    x, y, rw, rh = _SETTLE_REGIONS[name]
    box = (round(x * w), round(y * h), round((x + rw) * w), round((y + rh) * h))
    return _cassette_ocr(frame.crop(box), origin=(box[0], box[1])) or []


def _settle_bright(frame, w: int, h: int, cx: float, cy: float,
                   half_w: float = 0.006, half_h: float = 0.0055) -> float:
    """Mean luminance of a small patch; used for radio dots and tabs."""
    xa = max(0, round((cx - half_w) * w))
    xb = min(w, round((cx + half_w) * w))
    ya = max(0, round((cy - half_h) * h))
    yb = min(h, round((cy + half_h) * h))
    if xb <= xa or yb <= ya:
        return 0.0
    pixels = [frame.getpixel((x, y))[:3]
              for y in range(ya, yb, 2)
              for x in range(xa, xb, 2)]
    if not pixels:
        return 0.0
    return sum(max(p) for p in pixels) / len(pixels)


@mcp.tool()
def daily_settlement_bd2(
    attribute: str | None = None,
    run: bool = False,
    timeout: float = 180.0,
    dry_run: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Run the daily settlement: raise 哥布林遗迹 and 圣石洞穴 to MAX, then optionally start it.

    Walks front -> 每日结算 -> settlement page. 哥布林遗迹 is set to MAX only when
    its difficulty reads 极难 (otherwise it is left alone and reported). The
    stone row is opened through 圣石洞穴 设置, difficulty is forced to 极难, and
    one cave is picked: `attribute` accepts 火/水/风/光/暗 (or 火之洞穴 ...); when
    omitted the least remaining stone is used, read from the five counts that the
    modal shows at the far right (same data as find_least_stone_bd2). Then the
    stone row is raised to MAX too.

    MAX is verified by clicking it twice and requiring the displayed count to
    stop changing - the ceiling itself is never hard-coded, because 30/10 today
    may be different tomorrow. The 一键进行 button is clicked exactly once, and
    only when `run=True`; by default the tool stops right before it and returns
    reason="ready_to_run". dry_run reports the current page without clicking.
    timeout is clamped to 40..360 s.

    Running it a second time on the same game day is refused: the completion
    is recorded in ``.daily_state.json`` (UTC+8 date) and a repeat call returns
    ``reason="already_ran_today"`` unless ``force=True``. This exists because a
    stray click on 2026-12-11 landed on 一键进行 and ran the whole settlement
    again, spending a second batch of 哥布林 / 圣石 entries.
    """
    try:
        import settlement_daily as flow
    except ImportError:  # server started from a different working directory
        import sys as _sys
        _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import settlement_daily as flow

    try:
        _find_game_window()
    except (GameWindowNotFound, RuntimeError) as exc:
        return _screen_unavailable(exc)

    # Refuse a second consuming run on the same game day (see the docstring).
    if run and not force:
        try:
            import daily_marker as _marker
        except ImportError:  # server started from a different working directory
            import sys as _sys
            _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import daily_marker as _marker
        already = _marker.done("settlement")
        if already:
            return {
                "ok": False,
                "reason": "already_ran_today",
                "ran_at": already,
                "date": _marker.today(),
                "message": "每日结算今天已经跑过了；确实要再跑一次就传 force=True。",
            }

    want = flow.normalize_attribute(attribute)
    if attribute not in (None, "") and want is None:
        return _screen_bad(ValueError(
            f"attribute {attribute!r} is not one of 火/水/风/光/暗"))

    def observe() -> dict[str, Any]:
        ctx = _screen_open()
        frame = _screen_grab(ctx)
        w, h = frame.size
        obs: dict[str, Any] = {"client_size": [w, h]}

        title = _settle_ocr(frame, "dialog_title")
        if any("圣石洞穴设置" in flow.norm(box.get("raw", "")) for box in title):
            rows = flow.parse_dialog_rows(_settle_ocr(frame, "dialog_list"), w, h)
            counts = flow.parse_hud_counts(_settle_ocr(frame, "dialog_hud"), h)
            selected = None
            for cave, row in rows.items():
                if _settle_bright(frame, w, h, _SETTLE_RADIO_X, row["y"]) >= 60.0:
                    selected = row["attr"]
                    break
            obs.update({
                "page": "dialog",
                "dialog": {
                    "title": True,
                    "rows": rows,
                    "counts": counts,
                    "selected": selected,
                    "hard": _settle_bright(frame, w, h, *_SETTLE_HARD_TAB,
                                           half_w=0.020, half_h=0.008) >= 70.0,
                    "hard_point": list(_SETTLE_HARD_TAB),
                    "ok_point": list(_SETTLE_OK_BUTTON),
                },
            })
            return obs

        left = _settle_ocr(frame, "left")
        texts = [flow.norm(box.get("raw", "")) for box in left]
        if any(name in text for text in texts
               for name in ("哥布林遗迹", "史莱姆王国")):
            obs.update({
                "page": "settlement",
                "rows": flow.parse_rows(left, w, h),
                "buttons": flow.parse_buttons(_settle_ocr(frame, "ctrl"), w, h),
                "counts": flow.parse_counts(_settle_ocr(frame, "count"), h),
            })
            key = next((box for box in _settle_ocr(frame, "onekey")
                        if "键进行" in str(box.get("raw", ""))), None)
            obs["onekey"] = ([round(float(key["cx"]) / w, 4),
                              round(float(key["cy"]) / h, 4)] if key else None)
            return obs

        front = _settle_ocr(frame, "front")
        front_text = "".join(flow.norm(box.get("raw", "")) for box in front)
        if any(name in front_text for name in ("我的小屋", "好友", "公会")):
            label = next((box for box in front
                          if "每日结算" in flow.norm(box.get("raw", ""))),
                         None)
            column = next((box for box in front
                           if flow.norm(box.get("raw", "")) in
                           (flow.norm("我的小屋"), flow.norm("好友"), flow.norm("公会"))),
                          None)
            obs["page"] = "front"
            obs["front_icon"] = (
                [round(float(column["cx"]) / w, 4), round(float(label["cy"]) / h, 4)]
                if label and column else None
            )
            return obs

        obs["page"] = "unknown"
        return obs

    def act(action: dict[str, Any]) -> dict[str, Any]:
        ctx = _screen_open()
        w, h = ctx["width"], ctx["height"]
        # Every point the flow produces is client-normalised.
        scaled = dict(action)
        if action.get("kind") == "click":
            scaled["x"] = round(action["x"] * w)
            scaled["y"] = round(action["y"] * h)
        elif action.get("kind") == "drag":
            scaled["x1"] = round(action["x1"] * w)
            scaled["y1"] = round(action["y1"] * h)
            scaled["x2"] = round(action["x2"] * w)
            scaled["y2"] = round(action["y2"] * h)
            scaled["duration"] = float(action.get("duration", 0.6))
        _screen_act(ctx, scaled)
        return {"performed": True}

    if dry_run:
        return {"ok": True, "reason": "dry_run", "observation": observe()}

    result = flow.SettlementFlow(observe, act, attribute=want,
                                 run=run, timeout=timeout).run()
    if result.get("run_started"):
        try:
            import daily_marker as _marker
        except ImportError:  # pragma: no cover - import path already fixed above
            import sys as _sys
            _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import daily_marker as _marker
        result["marker"] = _marker.mark("settlement")
    return result


# ---------------------------------------------------------------------------
# Daily equipment craft: front -> 背包 -> 头盔 -> 装备 -> 装备制作 -> N row
# -> 佣兵剑 / 佣兵手杖 -> MAX -> 强化设置 (强化值=7, 自动分解 on) -> 强化
# -> 强化结果 -> 确认 -> back to front. Pure decision logic: craft_daily.py.
# Rules taught 2026-12-01: one weapon per day, sword first; the sword is kept
# only when its MAX reaches a full 2000 batch; 单个目标强化值 is always 7 and
# 金额上限 stays at 1,000,000; 自动分解 must be ON; finish on the front page.
# ---------------------------------------------------------------------------

_CRAFT_REGIONS = {
    "top": (0.00, 0.00, 1.00, 0.24),
    "bottom": (0.00, 0.86, 0.80, 0.14),
    "centre": (0.26, 0.18, 0.50, 0.65),
    "title": (0.05, 0.03, 0.30, 0.12),
    "quantity": (0.15, 0.85, 0.30, 0.10),
    "enhance_value": (0.27, 0.30, 0.12, 0.06),
    "toggle_row": (0.27, 0.50, 0.20, 0.09),
}


def _craft_ocr(frame, name: str) -> list[dict[str, Any]]:
    w, h = frame.size
    x, y, rw, rh = _CRAFT_REGIONS[name]
    box = (round(x * w), round(y * h), round((x + rw) * w), round((y + rh) * h))
    return _cassette_ocr(frame.crop(box), origin=(box[0], box[1])) or []


def _craft_digits(boxes) -> int | None:
    """'465个' / '2,000个' / '7' -> int；纯数字判断会漏掉带单位的那一格。"""
    for box in boxes:
        raw = str(box.get("raw", ""))
        digits = "".join(ch for ch in raw if ch.isdigit() or ch == ",")
        digits = digits.replace(",", "")
        if not digits:
            continue
        try:
            return int(digits)
        except ValueError:
            continue
    return None


class _CraftDriver:
    """Supplies craft_daily.CraftDailyFlow with observations and inputs."""

    settle_seconds = 0.8
    drag_settle_seconds = 0.45

    def __init__(self, flow):
        self.flow = flow
        self._dynamic_points: dict[str, tuple[float, float]] = {}

    def _grab(self):
        ctx = _screen_open()
        return ctx, _screen_grab(ctx)

    def clear_dynamic_points(self) -> None:
        self._dynamic_points.clear()

    def find_n_row(self) -> dict[str, Any] | None:
        _ctx, frame = self._grab()
        hit = self.flow.detect_n_row(frame)
        if hit is not None:
            self._dynamic_points["n_cell_sword"] = hit["n_cell_sword"]
            self._dynamic_points["n_cell_staff"] = hit["n_cell_staff"]
        return hit

    def grid_fingerprint(self):
        _ctx, frame = self._grab()
        return self.flow.grid_fingerprint(frame)

    def observe(self) -> dict[str, Any]:
        _ctx, frame = self._grab()
        w, h = frame.size
        texts = [box["raw"] for box in _craft_ocr(frame, "top")]
        # 装备页的三个按钮在底部，制作列表页的「查看详情」在顶部，两页都会命中
        # 彼此的关键词，所以顶部和底部必须一起读。
        texts += [box["raw"] for box in _craft_ocr(frame, "bottom")]
        page = self.flow.classify(texts)
        # 弹窗是覆盖层，盖在详情页上时前后两层文本会同时出现，必须补读中央。
        if page in ("detail", "settings", "result", "unknown"):
            texts += [box["raw"] for box in _craft_ocr(frame, "centre")]
            page = self.flow.classify(texts)

        obs: dict[str, Any] = {"page": page, "texts": texts,
                               "client_size": [w, h]}
        if page == "detail":
            obs["title"] = "".join(
                box["raw"] for box in _craft_ocr(frame, "title")
            )
            obs["quantity"] = _craft_digits(_craft_ocr(frame, "quantity"))
        return obs

    # -- single-ROI reads used inside the retry loops -----------------------
    def enhance_value(self) -> int | None:
        _ctx, frame = self._grab()
        w, h = frame.size
        x, y, rw, rh = _CRAFT_REGIONS["enhance_value"]
        box = (round(x * w), round(y * h), round((x + rw) * w), round((y + rh) * h))
        crop = frame.crop(box)
        val = _craft_digits(_cassette_ocr(crop, origin=(box[0], box[1]), rec_only=True) or [])
        if val is not None:
            return val
        return _craft_digits(_cassette_ocr(crop, origin=(box[0], box[1])) or [])

    def autodismantle(self) -> bool | None:
        _ctx, frame = self._grab()
        row = [box["raw"] for box in _craft_ocr(frame, "toggle_row")]
        state, _ignored = self.flow.settings_state(row)
        return state

    def amount(self) -> int | None:
        _ctx, frame = self._grab()
        for text in [box["raw"] for box in _craft_ocr(frame, "centre")]:
            if any(ch in text for ch in (",", "K", "k", "M", "m")):
                value = self.flow.parse_money(text)
                if value:
                    return value
        return None

    def click(self, name: str) -> None:
        nx, ny = self._dynamic_points.get(name, self.flow.POINTS[name])
        if name == "enhance":
            # 这是唯一花钱的按钮：按下去之前重读整页，强化值不是 7 或自动分解
            # 没开就绝不点。
            if (self.observe().get("page") != "settings"
                    or self.enhance_value() != self.flow.TARGET_ENHANCE
                    or self.autodismantle() is not True):
                raise RuntimeError("enhance_not_confirmed")
        ctx = _screen_open()
        _screen_act(ctx, {"kind": "click",
                          "x": round(nx * ctx["width"]),
                          "y": round(ny * ctx["height"])})

    def drag_up(self) -> None:
        ctx = _screen_open()
        w, h = ctx["width"], ctx["height"]
        _screen_act(ctx, {"kind": "drag", "duration": 0.5,
                          "x1": round(0.586 * w), "y1": round(0.677 * h),
                          "x2": round(0.586 * w), "y2": round(0.169 * h)})


@mcp.tool()
def daily_equip_craft_bd2(timeout: float = 300.0, dry_run: bool = False,
                          stop_before_enhance: bool = False,
                          force: bool = False) -> dict[str, Any]:
    """Run the daily equipment craft in ONE local call (taught 2026-12-01).

    Front page -> 背包 -> 头盔 -> 装备 -> 装备制作 -> scroll the list to its
    end -> take the N row's first cell (佣兵剑). If its MAX quantity is below
    a full 2000 batch, go back and take the second cell (佣兵手杖) instead.
    Then 强化设置: force 单个目标强化值 to 7, switch 自动分解 ON, and finally
    强化 -> 确认 -> back to the front page.

    The game remembers neither the toggle nor the value, so both are re-read
    and corrected on every run. The 强化 button is guarded by a fresh page
    read: no click is sent unless the dialog is open, the value reads 7 and
    自动分解 is on. Nothing else is clicked, and no other branch of the UI is
    touched. dry_run reports one observation and sends no
    input; stop_before_enhance stops right after the settings are verified so
    the run can be inspected without spending gold.

    Running a second consuming craft on the same game day is refused via
    ``.daily_state.json`` (UTC+8 date) unless ``force=True``.
    """
    try:
        import craft_daily as flow
    except ImportError:  # server started from a different working directory
        import sys as _sys
        _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import craft_daily as flow

    try:
        _find_game_window()
    except (GameWindowNotFound, RuntimeError) as exc:
        return _screen_unavailable(exc)

    if not dry_run and not stop_before_enhance and not force:
        try:
            import daily_marker as _marker
        except ImportError:
            import sys as _sys
            _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import daily_marker as _marker
        already = _marker.done("equip_craft")
        if already:
            return {
                "ok": False,
                "reason": "already_ran_today",
                "ran_at": already,
                "date": _marker.today(),
                "message": "每日装备制作今天已经跑过了；确实要再跑一次就传 force=True。",
            }

    driver = _CraftDriver(flow)
    if dry_run:
        return {"ok": True, "reason": "dry_run", "observation": driver.observe()}

    result = flow.CraftDailyFlow(
        driver, timeout=timeout, stop_before_enhance=stop_before_enhance
    ).run()
    if result.get("enhance_pressed"):
        try:
            import daily_marker as _marker
        except ImportError:
            import sys as _sys
            _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import daily_marker as _marker
        result["marker"] = _marker.mark("equip_craft")
    return result


# ---------------------------------------------------------------------------
# Daily refine: front -> 背包 -> 头盔(装备页) -> 星形排序 -> 按自定义标记排序
# -> 随机带星格 -> 详情 -> 精炼 -> 连续精炼设置(反复次数 2000-3000, 目标分数 24)
# -> 精炼 -> 精炼结果 -> 确认 -> back x2 -> front. Pure logic: refine_daily.py.
# Rules taught 2026-12-06: one random starred equipment per day; a single refine
# run completes the daily task; the target score does NOT have to be reached.
# ---------------------------------------------------------------------------

_REFINE_REGIONS = {
    "top": (0.00, 0.00, 1.00, 0.22),
    "bottom": (0.00, 0.86, 0.85, 0.10),
    "sort": (0.72, 0.05, 0.28, 0.60),
    "dialog": (0.28, 0.20, 0.45, 0.60),
    "mid": (0.10, 0.28, 0.42, 0.42),
    "buttons": (0.55, 0.60, 0.30, 0.18),
}

# 装备网格：8 列 x 6 行，格子 168px；首格左上角 (962,202)，星标在格内
# (+25,+100) 处（实测 2026-12-06，白星连通域 26x25 / 面积 297），
# 全部以 1440 高度为基准做等比换算。
_GRID_LEFT, _GRID_TOP = 962.0, 202.0
_GRID_CELL = 168.0
_GRID_COLS, _GRID_ROWS = 8, 6
_STAR_DX, _STAR_DY = 25.0, 100.0
_STAR_AREA = 297.0
_STAR_BASE = 1440.0


def _refine_ocr(frame, name: str) -> list[dict[str, Any]]:
    w, h = frame.size
    x, y, rw, rh = _REFINE_REGIONS[name]
    box = (round(x * w), round(y * h), round((x + rw) * w), round((y + rh) * h))
    return _cassette_ocr(frame.crop(box), origin=(box[0], box[1])) or []


# 弹窗里「反复次数」「设置目标分数」的读数必须整格匹配：同一 ROI 里还有
# 「反复次数」标签和「（最多5000次）」这类说明文字，只要含「次/分」就取
# 会把 5000 当成当前值，滑块怎么推都「超范围」。
_REFINE_VALUE_RE = {
    "次": re.compile(r"^([\d,]+)\s*次$"),
    "分": re.compile(r"^([\d,]+)\s*分$"),
}


def _refine_read_value(boxes, unit: str) -> str | None:
    pattern = _REFINE_VALUE_RE[unit]
    for box in boxes:
        raw = str(box.get("raw", "")).strip()
        if pattern.match(raw):
            return raw
    return None


class _RefineDriver:
    """Supplies refine_daily.RefineDailyFlow with observations and inputs."""

    settle_seconds = 1.1

    def __init__(self, flow):
        self.flow = flow
        self._last_frame = None
        self._dynamic_points: dict[str, tuple[float, float]] = {}

    # -- capture ------------------------------------------------------------
    def _grab(self):
        ctx = _screen_open()
        return ctx, _screen_grab(ctx)

    def _frame(self):
        if self._last_frame is None:
            _ctx, self._last_frame = self._grab()
        return self._last_frame

    # -- star badge ---------------------------------------------------------
    def _starred_cells(self, frame) -> list[tuple[int, int]]:
        """找出带「自定义标记」白星的格子。

        星标是固定精灵图：深色圆底 + 白色五角星，白星连通域稳定为
        26x25 / 面积 297（1440 高度基准）。锁图标与格子下方的标记小图标
        都只有 12~15px 宽、面积 90~130，按尺寸区间就能排除；再要求质心
        落在格内固定偏移处 ±16px，基本不会误判。
        """
        try:
            import cv2
            import numpy as np
        except ImportError:
            return []
        arr = np.asarray(frame.convert("RGB")).astype(int)
        h, w = arr.shape[:2]
        mx = arr.max(axis=2)
        mn = arr.min(axis=2)
        mask = ((mx > 225) & ((mx - mn) < 28)).astype(np.uint8)
        count, _labels, stats, centroids = cv2.connectedComponentsWithStats(mask, 8)
        # 客户区高度会变（实测 1440 与 1476），但装备网格并不一定跟着窗口
        # 缩放：2560x1476 下网格仍是 1440 基准的固定像素（星标 26x25、间距
        # 168），按 h/1440 放大期望位置会让每颗星偏出判定框。依次尝试两种
        # 尺度，取真正认出星标的那个，并记住它供 click_cell 使用。
        scales = []
        for candidate in (1.0, h / _STAR_BASE):
            if candidate not in scales:
                scales.append(candidate)
        for scale in scales:
            want_area = _STAR_AREA * scale * scale
            cell = _GRID_CELL * scale
            tol = 16 * scale
            found: list[tuple[int, int]] = []
            for idx in range(1, count):
                area = stats[idx, cv2.CC_STAT_AREA]
                if not (0.55 * want_area <= area <= 1.7 * want_area):
                    continue
                bw = stats[idx, cv2.CC_STAT_WIDTH]
                bh = stats[idx, cv2.CC_STAT_HEIGHT]
                if not (20 * scale <= bw <= 32 * scale and 20 * scale <= bh <= 32 * scale):
                    continue
                cx = float(centroids[idx][0])
                cy = float(centroids[idx][1])
                col = round((cx - (_GRID_LEFT + _STAR_DX) * scale) / cell)
                row = round((cy - (_GRID_TOP + _STAR_DY) * scale) / cell)
                if not (0 <= col < _GRID_COLS and 0 <= row < _GRID_ROWS):
                    continue
                expect_x = (_GRID_LEFT + col * _GRID_CELL + _STAR_DX) * scale
                expect_y = (_GRID_TOP + row * _GRID_CELL + _STAR_DY) * scale
                if abs(cx - expect_x) <= tol and abs(cy - expect_y) <= tol:
                    found.append((int(col), int(row)))
            if found:
                self._grid_scale = scale
                return sorted(set(found))
        return []

    # -- observation --------------------------------------------------------
    def observe(self) -> dict[str, Any]:
        ctx, frame = self._grab()
        self._last_frame = frame
        w, h = frame.size
        boxes: dict[str, list] = {}
        texts: list[str] = []
        for name in ("top", "bottom"):
            got = _refine_ocr(frame, name)
            boxes[name] = got
            texts += [str(b.get("raw", "")) for b in got]
        page = self.flow.classify(texts)
        # 弹窗/详情/排序都是覆盖层，前后两层文本会同时出现，必须补读中间。
        # refine 也要补读：连续精炼设置弹窗是盖在精炼页上的，不补读就永远
        # 认不到「反复次数 / 设置目标分数」。
        if page in ("unknown", "equipment", "detail", "settings", "result",
                    "sort", "refine"):
            for name in ("sort", "dialog", "mid", "buttons"):
                got = _refine_ocr(frame, name)
                boxes[name] = got
                texts += [str(b.get("raw", "")) for b in got]
            page = self.flow.classify(texts)

        obs: dict[str, Any] = {"page": page, "texts": texts,
                               "client_size": [w, h]}
        if page == "sort":
            obs["sort_items"] = [
                {"text": str(b.get("raw", "")),
                 "x": round(float(b["cx"]) / w, 4),
                 "y": round(float(b["cy"]) / h, 4)}
                for b in boxes.get("sort", [])
            ]
        if page == "settings":
            dlg = boxes.get("dialog", [])
            obs["repeat_text"] = _refine_read_value(dlg, "次")
            obs["target_text"] = _refine_read_value(dlg, "分")
        if page == "detail":
            obs["title"] = "".join(str(b.get("raw", "")) for b in boxes.get("mid", []))
            refine_btn = next(
                (b for b in boxes.get("buttons", [])
                 if self.flow.norm(b.get("raw", "")) == "精炼"),
                None,
            )
            if refine_btn is not None:
                self._dynamic_points["detail_refine"] = (
                    round(float(refine_btn["cx"]) / w, 4),
                    round(float(refine_btn["cy"]) / h, 4),
                )
        if page in ("equipment", "sort"):
            # 排序菜单是覆盖层：菜单开着时网格仍然可读、可点，星标照常检测。
            obs["starred"] = self._starred_cells(frame)
        return obs

    # -- single-ROI reads used inside the retry loops -----------------------
    def repeat(self):
        _ctx, frame = self._grab()
        self._last_frame = frame
        return _refine_read_value(_refine_ocr(frame, "dialog"), "次")

    def target(self):
        _ctx, frame = self._grab()
        self._last_frame = frame
        return _refine_read_value(_refine_ocr(frame, "dialog"), "分")

    # -- inputs -------------------------------------------------------------
    def click(self, name: str) -> None:
        nx, ny = self._dynamic_points.get(name, self.flow.POINTS[name])
        if name == "dialog_refine":
            # 唯一花钱的按钮：按下去之前重读整页，页面对不上就不点。
            if self.observe().get("page") != "settings":
                raise RuntimeError("refine_not_confirmed")
        self.click_point(nx, ny)

    def click_point(self, nx: float, ny: float) -> None:
        ctx = _screen_open()
        _screen_act(ctx, {"kind": "click",
                          "x": round(nx * ctx["width"]),
                          "y": round(ny * ctx["height"])})

    def click_cell(self, col: int, row: int) -> None:
        ctx = _screen_open()
        w, h = ctx["width"], ctx["height"]
        # 用 _starred_cells 认出星标时记住的尺度；没有则退回旧的比例换算。
        scale = getattr(self, "_grid_scale", h / _STAR_BASE)
        cell = _GRID_CELL * scale
        x = (_GRID_LEFT * scale) + col * cell + cell / 2
        y = (_GRID_TOP * scale) + row * cell + cell / 2
        _screen_act(ctx, {"kind": "click", "x": round(x), "y": round(y)})

    def drag_slider(self) -> None:
        """把排序菜单的列表内容往上拖，露出屏幕外的「自定义标记」那一项。

        注意这里拖的是菜单内容而不是右侧滚动条：菜单一屏只放 4 项，
        自定义标记在最底下，拖滚动条的手感太滑。
        """
        ctx = _screen_open()
        w, h = ctx["width"], ctx["height"]
        _screen_act(ctx, {"kind": "drag", "duration": 0.7,
                          "x1": round(0.832 * w), "y1": round(0.389 * h),
                          "x2": round(0.832 * w), "y2": round(0.208 * h)})

    def close_sort_menu(self) -> None:
        """点顶栏空白处关掉排序菜单。

        星形按钮再点一次会**撤销**刚选的排序，ESC 完全没反应，
        只有点菜单外的空白处才会「保持当前排序并收起」。
        """
        ctx = _screen_open()
        _screen_act(ctx, {"kind": "click",
                          "x": round(0.650 * ctx["width"]),
                          "y": round(0.040 * ctx["height"])})


@mcp.tool()
def daily_refine_bd2(timeout: float = 420.0, dry_run: bool = False,
                     stop_before_refine: bool = False,
                     force: bool = False) -> dict[str, Any]:
    """Run the daily refine in ONE local call (taught 2026-12-06).

    Front page -> 背包 -> 头盔 -> 装备页 -> the star button at the top right
    -> drag the menu's white slider to its end -> 按自定义标记排序, so every
    marked equipment sits in the first row. One cell is picked at random from
    the ones whose star badge is positively detected (a cell without a star is
    never clicked), then 详情 -> 精炼 -> 连续精炼.

    In the 连续精炼 dialog the 反复次数 slider is clicked once in the middle
    and must land inside 2000-3000 (nudged otherwise), and 设置目标分数 is
    pushed to its maximum 24 with the + button. Only then is 精炼 pressed —
    the single spending action, guarded by a fresh page and value read.

    Reaching the target score is not required: the refine action itself is the
    daily task. The run ends with 确认 and back to the front page.

    dry_run reports one observation and sends no input; stop_before_refine
    stops right after the settings are verified so the dialog can be inspected
    without spending gold. Running a second consuming refine on the same game
    day is refused via ``.daily_state.json`` (UTC+8 date) unless ``force=True``.
    """
    try:
        import refine_daily as flow
    except ImportError:  # server started from a different working directory
        import sys as _sys
        _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import refine_daily as flow

    try:
        _find_game_window()
    except (GameWindowNotFound, RuntimeError) as exc:
        return _screen_unavailable(exc)

    if not dry_run and not stop_before_refine and not force:
        try:
            import daily_marker as _marker
        except ImportError:
            import sys as _sys
            _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import daily_marker as _marker
        already = _marker.done("refine")
        if already:
            return {
                "ok": False,
                "reason": "already_ran_today",
                "ran_at": already,
                "date": _marker.today(),
                "message": "每日精炼今天已经跑过了；确实要再跑一次就传 force=True。",
            }

    driver = _RefineDriver(flow)
    if dry_run:
        return {"ok": True, "reason": "dry_run", "observation": driver.observe()}

    result = flow.RefineDailyFlow(
        driver, timeout=timeout, stop_before_refine=stop_before_refine
    ).run()
    if result.get("refine_pressed"):
        try:
            import daily_marker as _marker
        except ImportError:
            import sys as _sys
            _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import daily_marker as _marker
        result["marker"] = _marker.mark("refine")
    return result


# ---------------------------------------------------------------------------
# Daily event Challenge 15 quick-battle (魔兽日常, taught 2026-12-27).
# front -> 魔兽追踪者解锁 -> 挑战战斗 -> 校验 挑战战斗15 且 快速战斗 亮起
# -> 快速战斗 -> MAX -> 战斗 -> 关闭 REWARD -> back x2 -> front.
# Pure decision logic: event_challenge_daily.py.
# ---------------------------------------------------------------------------

_EVENT_CHALLENGE_REGIONS = {
    "top": (0.00, 0.00, 1.00, 0.22),
    "banner": (0.76, 0.58, 0.22, 0.28),
    "hub_bottom": (0.18, 0.72, 0.66, 0.24),
    "stage_title": (0.38, 0.10, 0.34, 0.12),
    "challenge_btns": (0.38, 0.85, 0.58, 0.13),
    "modal": (0.25, 0.20, 0.50, 0.62),
    "reward": (0.30, 0.24, 0.40, 0.72),
}


def _event_ocr(frame, name: str) -> list[dict[str, Any]]:
    w, h = frame.size
    x, y, rw, rh = _EVENT_CHALLENGE_REGIONS[name]
    box = (round(x * w), round(y * h), round((x + rw) * w), round((y + rh) * h))
    return _cassette_ocr(frame.crop(box), origin=(box[0], box[1])) or []


class _EventChallengeDriver:
    """Supplies event_challenge_daily.EventChallengeFlow with observations and inputs."""

    settle_seconds = 1.2

    def __init__(self, flow):
        self.flow = flow
        self._dynamic_points: dict[str, tuple[float, float]] = {}

    def _grab(self):
        ctx = _screen_open()
        return ctx, _screen_grab(ctx)

    def _quick_battle_lit(self, frame, btn_box: dict[str, Any] | None) -> bool:
        import numpy as np

        w, h = frame.size
        if btn_box is not None:
            cx, cy = float(btn_box["cx"]), float(btn_box["cy"])
            x0 = max(0, int(cx - 0.055 * w))
            x1 = min(w, int(cx + 0.055 * w))
            y0 = max(0, int(cy - 0.022 * h))
            y1 = min(h, int(cy + 0.022 * h))
        else:
            x0, x1 = round(0.54 * w), round(0.66 * w)
            y0, y1 = round(0.895 * h), round(0.945 * h)
        arr = np.asarray(frame.crop((x0, y0, x1, y1)).convert("RGB"), dtype=np.float32)
        if arr.size == 0:
            return False
        # Verified 2026-12-27 on 2560x1476: lit pill p75_luma ≈ 216.7,
        # greyed/disabled pill p75_luma ≈ 28.3.
        return float(np.percentile(arr.mean(axis=2), 75)) >= 150.0

    def observe(self) -> dict[str, Any]:
        _ctx, frame = self._grab()
        w, h = frame.size
        top = _event_ocr(frame, "top")
        texts = [str(b.get("raw", "")) for b in top]
        page = self.flow.classify(texts)

        # Check overlay / hub / challenge regions depending on what top read.
        modal_boxes: list[dict[str, Any]] = []
        reward_boxes: list[dict[str, Any]] = []
        hub_boxes: list[dict[str, Any]] = []
        btn_boxes: list[dict[str, Any]] = []

        if page != "front":
            modal_boxes = _event_ocr(frame, "modal")
            texts_modal = texts + [str(b.get("raw", "")) for b in modal_boxes]
            p2 = self.flow.classify(texts_modal)
            if p2 in ("reward", "quick_modal"):
                page = p2
            else:
                reward_boxes = _event_ocr(frame, "reward")
                p3 = self.flow.classify(texts_modal + [str(b.get("raw", "")) for b in reward_boxes])
                if p3 == "reward":
                    page = "reward"

        if page in ("unknown", "challenge"):
            hub_boxes = _event_ocr(frame, "hub_bottom")
            p_hub = self.flow.classify(texts + [str(b.get("raw", "")) for b in hub_boxes])
            if p_hub == "event_hub":
                page = "event_hub"

        obs: dict[str, Any] = {
            "page": page,
            "client_size": [w, h],
            "ap": self.flow.parse_ap([str(b.get("raw", "")) for b in top]),
        }

        if page == "front":
            banner_boxes = _event_ocr(frame, "banner")
            hit = next(
                (b for b in banner_boxes
                 if any(k in str(b.get("raw", "")) for k in ("魔兽追踪", "魔兽", "追踪者", "解锁"))),
                None,
            )
            obs["has_event_banner"] = hit is not None
            if hit is not None:
                self._dynamic_points["event_banner"] = (
                    round(float(hit["cx"]) / w, 4),
                    round(float(hit["cy"]) / h, 4),
                )

        elif page == "event_hub":
            if not hub_boxes:
                hub_boxes = _event_ocr(frame, "hub_bottom")
            hit = next(
                (b for b in hub_boxes if "挑战战斗" in str(b.get("raw", ""))),
                None,
            )
            if hit is not None:
                self._dynamic_points["challenge_entry"] = (
                    round(float(hit["cx"]) / w, 4),
                    round(max(0.05, float(hit["cy"]) / h - 0.085), 4),
                )

        elif page == "challenge":
            title_boxes = _event_ocr(frame, "stage_title")
            stage_hit = next(
                (str(b.get("raw", "")) for b in title_boxes
                 if "挑战战斗" in str(b.get("raw", ""))),
                None,
            )
            obs["stage_title"] = stage_hit
            btn_boxes = _event_ocr(frame, "challenge_btns")
            qb = next(
                (b for b in btn_boxes if "快速战斗" in str(b.get("raw", ""))),
                None,
            )
            obs["quick_battle_lit"] = self._quick_battle_lit(frame, qb)
            if qb is not None:
                self._dynamic_points["quick_battle"] = (
                    round(float(qb["cx"]) / w, 4),
                    round(float(qb["cy"]) / h, 4),
                )

        elif page == "quick_modal":
            if not modal_boxes:
                modal_boxes = _event_ocr(frame, "modal")
            modal_texts = [str(b.get("raw", "")) for b in modal_boxes]
            obs["modal_stage"] = next(
                (t for t in modal_texts if "挑战战斗" in t), None
            )
            obs["battle_count"] = self.flow.parse_battle_count(modal_texts)
            for b in modal_boxes:
                raw = self.flow.norm(b.get("raw", ""))
                pt = (round(float(b["cx"]) / w, 4), round(float(b["cy"]) / h, 4))
                if raw == "max":
                    self._dynamic_points["modal_max"] = pt
                elif raw == "取消":
                    self._dynamic_points["modal_cancel"] = pt
                elif raw.startswith("战斗") and "次" not in raw and "快速" not in raw:
                    self._dynamic_points["modal_battle"] = pt

        return obs

    def click(self, name: str) -> None:
        nx, ny = self._dynamic_points.get(name, self.flow.POINTS[name])
        ctx = _screen_open()
        _screen_act(ctx, {
            "kind": "click",
            "x": round(nx * ctx["width"]),
            "y": round(ny * ctx["height"]),
        })


@mcp.tool()
def daily_event_challenge_bd2(
    timeout: float = 180.0,
    dry_run: bool = False,
    stop_before_battle: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Run the daily Event Challenge 15 quick-battle (魔兽日常) in ONE local call.

    Front page -> lower-right event banner (魔兽追踪者解锁) -> Event Hub ->
    挑战战斗 -> checks that stage is 挑战战斗15, daily AP > 0, and the 快速战斗
    button is lit (not greyed out). If 挑战战斗15 is locked/greyed out or AP is
    0/5, returns cleanly to the front page without fighting any lower stage.

    Otherwise opens 快速战斗 -> verifies 挑战战斗15 -> clicks MAX -> clicks 战斗
    -> dismisses the REWARD overlay -> returns to the front page.

    dry_run reports one observation with no input; stop_before_battle stops
    right after MAX is set without spending AP. A second consuming run on the
    same game day (UTC+8) is refused via ``.daily_state.json`` unless
    ``force=True``.
    """
    try:
        import event_challenge_daily as flow
    except ImportError:
        import sys as _sys
        _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import event_challenge_daily as flow

    try:
        _find_game_window()
    except (GameWindowNotFound, RuntimeError) as exc:
        return _screen_unavailable(exc)

    if not dry_run and not stop_before_battle and not force:
        try:
            import daily_marker as _marker
        except ImportError:
            import sys as _sys
            _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import daily_marker as _marker
        already = _marker.done("event_challenge")
        if already:
            return {
                "ok": False,
                "reason": "already_ran_today",
                "ran_at": already,
                "date": _marker.today(),
                "message": "魔兽日常（活动挑战战斗15）今天已经跑过了；确实要再跑一次就传 force=True。",
            }

    driver = _EventChallengeDriver(flow)
    if dry_run:
        return {"ok": True, "reason": "dry_run", "observation": driver.observe()}

    result = flow.EventChallengeFlow(
        driver, timeout=timeout, stop_before_battle=stop_before_battle
    ).run()
    if result.get("battle_pressed"):
        try:
            import daily_marker as _marker
        except ImportError:
            import sys as _sys
            _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import daily_marker as _marker
        result["marker"] = _marker.mark("event_challenge")
    return result


# ---------------------------------------------------------------------------
# Daily house: front -> 我的小屋 -> back to front (taught 2026-12-01).
# Pure decision logic: daily_home_gacha.run_daily_house
# Window / OCR / pre-input guard: daily_game_io.GameIO
# 每日免费抽抽乐 (run_daily_free_gacha) is deliberately NOT wired: the free
# quota was already used on 2026-12-01, so its consuming path cannot be
# verified until tomorrow. No paid or ticket draw is used as a fallback.
# ---------------------------------------------------------------------------


@mcp.tool()
def daily_house_bd2(timeout: float = 120.0, dry_run: bool = False) -> dict[str, Any]:
    """Visit 我的小屋 once and return to the front page in ONE local call.

    Recognises the front page by the verified top-band labels (我的小屋 / 好友 /
    公会 / 经营管理 / 街机游戏) plus a brightness check, clicks the 我的小屋 icon
    (label centre y - 0.043h), waits for the room page (调整布局 / 预设 /
    分享设置 / 编辑房间), then uses the upper-left back arrow until the front
    page is confirmed again. Every input is guarded by a fresh screenshot,
    window identity, foreground, geometry and image-consistency checks.

    Never edits the room, visits other players, likes anything, or touches any
    gacha / purchase button. Unknown or unsafe screens never receive input.
    dry_run performs observation only and sends no clicks.
    """
    try:
        import daily_home_gacha as flow
        import daily_game_io as io_mod
    except ImportError:  # server started from a different working directory
        import sys as _sys
        _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import daily_home_gacha as flow
        import daily_game_io as io_mod

    try:
        hwnd, pid = _find_game_window()
        _focus_game(hwnd)
    except (GameWindowNotFound, RuntimeError) as exc:
        return _screen_unavailable(exc)

    def snapshot():
        # Re-verify the same verified window on EVERY capture. identity is
        # (hwnd, left, top, width, height, pid), as required by GameIO.
        current_hwnd, current_pid = _find_game_window()
        if (current_hwnd, current_pid) != (hwnd, pid):
            raise RuntimeError("game window identity changed")
        left, top, width, height = _client_bounds(hwnd)
        image = _grab_client(left, top, width, height, hwnd=hwnd)
        if image.size != (width, height):
            raise RuntimeError("client capture has an unexpected size")
        return image, (hwnd, left, top, width, height, pid), bool(
            win32gui.GetForegroundWindow() == hwnd
        )

    def ocr(image):
        # One full-client OCR pass through the existing RapidOCR engine; its
        # boxes are already in client pixels, which the decision layer expects.
        return _cassette_ocr(image)

    def click(x: int, y: int):
        left, top, width, height = _client_bounds(hwnd)
        if not (0 <= x < width and 0 <= y < height):
            raise ValueError("click is outside the client area")
        win_input.click(left + int(x), top + int(y))

    game_io = io_mod.GameIO(snapshot, ocr, click)

    # The front page plays a rotating illustration with fade transitions. A
    # transition frame is not a page change, so skip unknown frames under a
    # bounded budget instead of failing the whole run on one dark frame.
    # This is wiring-level filtering only; the decision layer stays strict.
    state = {"unknown_frames": 0, "last_scene": None,
             "budget_end": time.monotonic() + timeout}

    def observe():
        while True:
            if (time.monotonic() >= state["budget_end"]
                    or state["unknown_frames"] >= 24):
                raise RuntimeError("no_stable_frame")
            frame = game_io.observe()
            scene = flow._scene(frame)
            state["last_scene"] = scene
            if scene == "unknown":
                state["unknown_frames"] += 1
                continue
            return frame

    attempts = 0
    while True:
        result = flow.run_daily_house(observe, game_io.act,
                                      timeout=timeout, dry_run=dry_run)
        attempts += 1
        # 前台立绘轮播会让「点击前图像门禁」偶发拒绝；这种拒绝不发送
        # 任何输入。小屋流程只有非消费导航，允许在全新观察上重跑。
        # 已完成、已提交任何动作或非上述两类失败，一律不重试。
        if (dry_run or attempts >= 3
                or result.get("completed")
                or result.get("submission_attempted")
                or result.get("reason") not in ("action_rejected", "observe_error")):
            break
        state.update(unknown_frames=0, last_scene=None,
                     budget_end=time.monotonic() + timeout)
        game_io._cached = None

    # Trim the bulky per-frame OCR evidence from the returned trace.
    for step in result.get("steps", []):
        evidence = step.get("evidence")
        if isinstance(evidence, dict):
            evidence.pop("boxes", None)
        action = step.get("action")
        if isinstance(action, dict) and isinstance(action.get("evidence"), dict):
            action["evidence"].pop("boxes", None)
    result["attempts"] = attempts
    result["transient_unknown_frames"] = state["unknown_frames"]
    result["last_scene"] = state["last_scene"]
    return result


# ---------------------------------------------------------------------------
# Fast-Slow Dual System (System 1 local fast path <-> System 2 VLM escalation)
# ---------------------------------------------------------------------------


@mcp.tool(structured_output=False)
def inspect_bd2_for_vlm(
    roi: list[float] | None = None,
    relative: bool = True,
    max_width: int = 1280,
    draw_grid: bool = True,
    include_ocr: bool = True,
    include_icons: bool = True,
    image_format: str = "jpeg",
) -> list[Any]:
    """System 2 visual inspector: return an annotated preview + Set-of-Mark manifest.

    Use this when System 1 fails (``unrecognized_page``, ``stuck``, drifting
    promo ``×``, Story-5 gold ring, unfamiliar modal). Returns BOTH a compact
    annotated image (downscaled to ``max_width`` with optional 0.1 coordinate
    grid and ``#1``/``#2`` boxes) AND a JSON manifest mapping each mark id to
    exact **full client coordinates** (``cx``, ``cy``, ``rx``, ``ry``) ready
    for ``click_bd2`` or ``learn_bd2_template``.
    """
    try:
        ctx = _screen_open()
    except (GameWindowNotFound, RuntimeError) as exc:
        return [_screen_unavailable(exc)]
    try:
        frame = _screen_grab(ctx)
        bundle = dual_system.build_vlm_inspection(
            frame,
            roi=roi,
            relative=relative,
            max_width=int(screen_ops.clamp_number(max_width, 320, 2560, default=1280)),
            draw_grid=bool(draw_grid),
            include_ocr=bool(include_ocr),
            include_icons=bool(include_icons),
            ocr_fn=_cassette_ocr if include_ocr else None,
            image_format=image_format,
        )
    except ValueError as exc:
        return [_screen_bad(exc)]
    except Exception as exc:
        return [{"ok": False, "reason": "inspect_failed", "message": str(exc)}]

    fast_vision.PERF.record_escalation()
    manifest = {
        "ok": True,
        "system": "system2_vlm",
        "client_size": bundle["client_size"],
        "preview_size": bundle["preview_size"],
        "roi": bundle["roi"],
        "mark_count": bundle["mark_count"],
        "marks": bundle["marks"],
    }
    return [Image(data=bundle["image_bytes"], format=bundle["format"]), manifest]


@mcp.tool()
def learn_bd2_template(
    name: str,
    x: float,
    y: float,
    box_w: int = 56,
    box_h: int = 56,
    search_roi: list[float] | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Promote a UI element found by System 2 into System 1's local template cache.

    Captures the live client, crops a grayscale patch centred at client pixel
    ``(x, y)`` of size ``box_w x box_h`` and saves it under
    ``mcp_server/.local_cache/<name>.png`` (gitignored, zero game assets in
    git). Future calls to ``match_bd2_template``, ``smart_locate_bd2`` or
    ``template_match`` conditions locate it in ~2-10 ms on CPU.
    ``search_roi`` is an optional relative ``[x, y, w, h]`` default search band.
    """
    try:
        ctx = _screen_open()
    except (GameWindowNotFound, RuntimeError) as exc:
        return _screen_unavailable(exc)
    try:
        if not (0 <= x < ctx["width"] and 0 <= y < ctx["height"]):
            raise ValueError(
                f"Point ({x}, {y}) is outside client area ({ctx['width']}x{ctx['height']})."
            )
        if search_roi is not None:
            screen_ops.resolve_roi(search_roi, ctx["width"], ctx["height"], relative=True)
        frame = _screen_grab(ctx)
        return _TEMPLATES.save_from_frame(
            name,
            frame,
            cx=x,
            cy=y,
            box_w=int(screen_ops.clamp_number(box_w, 12, 400, default=56)),
            box_h=int(screen_ops.clamp_number(box_h, 12, 400, default=56)),
            search_roi=search_roi,
            note=note,
        )
    except ValueError as exc:
        return _screen_bad(exc)


@mcp.tool()
def match_bd2_template(
    name: str,
    roi: list[float] | None = None,
    relative: bool = True,
    threshold: float = 0.85,
    click: bool = False,
    dry_run: bool = True,
    reject_ambiguous: bool = True,
) -> dict[str, Any]:
    """System 1 ultra-fast (~2-10 ms) local template lookup and optional click.

    Matches a template previously saved via ``learn_bd2_template`` against the
    live client using multi-scale OpenCV ``TM_CCOEFF_NORMED``. Never clicks
    unless ``click=True`` AND ``dry_run=False`` AND the match is confident and
    unambiguous.
    """
    try:
        ctx = _screen_open()
    except (GameWindowNotFound, RuntimeError) as exc:
        return _screen_unavailable(exc)
    try:
        frame = _screen_grab(ctx)
        res = _TEMPLATES.match(
            name,
            frame,
            roi=roi,
            relative=relative,
            threshold=screen_ops.clamp_number(threshold, 0.1, 1.0, default=0.85),
            reject_ambiguous=bool(reject_ambiguous),
        )
    except ValueError as exc:
        return _screen_bad(exc)

    res["clicked"] = False
    res["client_size"] = {"width": int(ctx["width"]), "height": int(ctx["height"])}
    if click and res.get("matched") and not dry_run:
        px, py = _screen_point(ctx, res["cx"], res["cy"])
        win_input.click(px, py)
        res["clicked"] = True
        res["reason"] = "matched_and_clicked"
    elif click and res.get("matched") and dry_run:
        res["reason"] = "dry_run_match"
    return res


@mcp.tool()
def list_bd2_templates(delete_name: str | None = None) -> dict[str, Any]:
    """List local templates in ``.local_cache/``, or delete one by name."""
    deleted = None
    if delete_name:
        try:
            deleted = {"name": delete_name, "removed": _TEMPLATES.delete(delete_name)}
        except ValueError as exc:
            return _screen_bad(exc)
    items = _TEMPLATES.list_templates()
    return {"ok": True, "count": len(items), "templates": items, "deleted": deleted}


@mcp.tool()
def smart_locate_bd2(
    template: str | None = None,
    texts: list[str] | None = None,
    roi: list[float] | None = None,
    relative: bool = True,
    template_threshold: float = 0.85,
    ocr_match: str = "best",
    ocr_exclude: list[str] | None = None,
    rec_only: bool = False,
    click: bool = False,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Fast-Slow router: try System 1 (template -> fast OCR), else escalate to System 2.

    1. If ``template`` is given and cached locally, runs OpenCV template
       matching (~2-10 ms).
    2. Otherwise, if ``texts`` is given, runs CPU-tuned RapidOCR inside ``roi``
       (~8 ms with ``rec_only=True``, ~120 ms with full det+rec).
    3. If neither matches uniquely, returns ``needs_system2=True`` with a clean
       escalation payload so the caller can invoke ``inspect_bd2_for_vlm`` and
       optionally promote the target via ``learn_bd2_template``.

    Never clicks unless ``click=True`` AND ``dry_run=False``.
    """
    if not template and not texts:
        return _screen_bad(ValueError("Supply at least one of 'template' or 'texts'."))
    try:
        ctx = _screen_open()
    except (GameWindowNotFound, RuntimeError) as exc:
        return _screen_unavailable(exc)
    try:
        frame = _screen_grab(ctx)
        verdict = dual_system.resolve_target_fast_slow(
            frame,
            template_store=_TEMPLATES,
            ocr_fn=_cassette_ocr,
            template=template,
            texts=texts,
            roi=roi,
            relative=relative,
            template_threshold=screen_ops.clamp_number(
                template_threshold, 0.1, 1.0, default=0.85
            ),
            ocr_match=ocr_match,
            ocr_exclude=ocr_exclude,
            rec_only=bool(rec_only),
        )
    except ValueError as exc:
        return _screen_bad(exc)

    verdict["clicked"] = False
    if click and verdict.get("ok") and not dry_run:
        pt = verdict["point"]
        px, py = _screen_point(ctx, pt["x"], pt["y"])
        win_input.click(px, py)
        verdict["clicked"] = True
        verdict["reason"] = f"{verdict['reason']}_and_clicked"
    elif click and verdict.get("ok") and dry_run:
        verdict["reason"] = f"{verdict['reason']}_dry_run"
    return verdict


@mcp.tool()
def get_bd2_perf_stats(reset: bool = False) -> dict[str, Any]:
    """Return in-process latency telemetry for capture, OCR, templates and System 2."""
    snap = fast_vision.PERF.snapshot()
    if reset:
        fast_vision.PERF.reset()
        snap["reset"] = True
    return {"ok": True, **snap}


if __name__ == "__main__":
    mcp.run()

