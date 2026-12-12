"""WASD walk-to-stage logic for the PVP hub.

Pure functions + callback injection — no pyautogui, no MCP, no game text.
Reference frame size: 1920x1080 (YES-BD2 calibration baseline).  All pixel
constants are in that coordinate system; callers scale to actual client size.

Design borrowed from YES-BD2 stage_walk.py (GPL-3.0); independently
implemented — no source copied, no template assets used.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, NamedTuple

import cv2
import numpy as np

# ---------------------------------------------------------------------------
# Reference geometry (1920 x 1080)
# ---------------------------------------------------------------------------

REF_W = 1920
REF_H = 1080

# Where the stage centre should sit on screen when the character stands on it.
# Calibrated on live 2560x1476 client (2026-11-28): character halo measured at
# (1259, 811) in client coords → (944, 593) in 1920x1080 reference.
STAGE_TARGET = (944, 593)

# Red ellipse (stage top) size + aspect filters.
STAGE_AREA_MIN = 6000
STAGE_AREA_MAX = 40000
STAGE_WIDTH_MAX = 400
STAGE_HEIGHT_MAX = 220
STAGE_ASPECT_MIN = 1.35
STAGE_ASPECT_MAX = 2.80
# Looser shape accepted when the stage is partially occluded.
COVERED_ASPECT_MIN = 1.0
COVERED_ASPECT_MAX = 3.60

# Screen-edge proximity that marks a patch as "cut".
EDGE_PIXELS = 2

# HUD regions where a red patch is never the stage (1080 reference).
# (x0, y0, x1, y1)
STAGE_HUD_BOXES = (
    (0,    0,    730,  270),   # minimap + season text + chat
    (790,  0,    1130, 70),    # resources bar
    (1530, 0,    1920, 185),   # top-right icons
    (1480, 680,  1920, 1080),  # skill wheel
    (170,  770,  400,  1000),  # on-screen arrow pad
    (790,  950,  1130, 1080),  # bottom buttons
)

# Character/party bounding box — a red patch here without the sword shape
# is clothing, not the stage marker.
PARTY_BOX = (830, 340, 1090, 600)

# WASD speed constants (pixels per second, 1080 reference).
# A/D ~650 px/s (measured 2026-11-05 on 4K PC at 1080p clone).
# W/S ~390 px/s (measured 2026-09-26).
PIXELS_PER_SECOND_X = 650.0
PIXELS_PER_SECOND_Y = 390.0

MIN_STEP_SECONDS = 0.06
MAX_STEP_SECONDS = 0.35

# Within this radius the character is considered "on" the stage.
ARRIVED_DISTANCE = 30.0

# A red patch that hasn't come this much closer in this many steps
# is not the stage (probably the bar carpet).
STAGE_PROGRESS_PIXELS = 20.0
STAGE_NO_PROGRESS_STEPS = 4

# A red patch this close to STAGE_TARGET means the party is hiding it.
STAGE_HIDDEN_NEAR = 80.0

# After a step, a red patch this far from its predicted position is a
# different object (bar carpet can be 500+ px away).
STAGE_JUMP_LIMIT = 250.0

# How far the view must move to count a step as "unblocked".
VIEW_MOVED_PIXELS = 10.0

# Play-area crop for phase-correlate scene shift (excludes HUD).
VIEW_BOX = (400, 280, 1520, 940)

# Opposite keys.
OPPOSITE = {"w": "s", "s": "w", "a": "d", "d": "a"}

# Short nudge taps tried when arrived but pre-battle screen hasn't opened.
NUDGE_SEQUENCE = (
    ("s", 0.08), ("a", 0.08), ("w", 0.08), ("w", 0.08),
    ("d", 0.08), ("d", 0.08), ("s", 0.08), ("s", 0.08),
)

# Hard cap on walk iterations.
WALK_MAX_STEPS = 80

# How many resets (定位修正) are allowed per walk.
RESETS_PER_WALK = 2


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

class StagePatch(NamedTuple):
    centre: tuple[int, int]
    area: int
    cut: bool      # near screen edge or under HUD
    shaped: bool   # full stage shape (False: partially occluded)


@dataclass
class WalkStep:
    keys: tuple[str, ...]  # one or two of wasd
    seconds: float

    def as_dict(self) -> dict[str, Any]:
        return {"keys": list(self.keys), "seconds": round(self.seconds, 3)}


@dataclass
class WalkResult:
    success: bool
    reason: str                      # arrived / pre_battle / stage_not_found / blocked / max_steps
    steps_taken: int = 0
    history: list[str] = field(default_factory=list)
    stage_last: tuple[int, int] | None = None


# ---------------------------------------------------------------------------
# Red-patch detection
# ---------------------------------------------------------------------------

def _scale_frame(frame_rgb: np.ndarray, ref_w: int = REF_W, ref_h: int = REF_H) -> np.ndarray:
    """Resize a client frame to the 1080 reference if needed."""
    h, w = frame_rgb.shape[:2]
    if w == ref_w and h == ref_h:
        return frame_rgb
    return cv2.resize(frame_rgb, (ref_w, ref_h), interpolation=cv2.INTER_AREA)


def _red_mask(frame_1080: np.ndarray) -> np.ndarray:
    # Input is RGB (from PIL screenshot).  Use COLOR_RGB2HSV directly.
    # OpenCV HSV H range: 0-180.
    # Pure red wraps at 0: h <= 15 or h >= 155 (covers crimson/scarlet).
    # Magenta/deep-rose (h ~ 140-155) is also included to catch the
    # PVP stage's actual colour which is biased toward magenta-red on
    # some clients. S >= 90, V >= 50 keep noise out.
    hsv = cv2.cvtColor(frame_1080, cv2.COLOR_RGB2HSV)
    h, s, v = cv2.split(hsv)
    return ((h <= 15) | (h >= 140)) & (s >= 90) & (v >= 50)


def _touches_edge(x: int, y: int, w: int, h: int, fw: int, fh: int) -> bool:
    return (x <= EDGE_PIXELS or y <= EDGE_PIXELS or
            x + w >= fw - EDGE_PIXELS or y + h >= fh - EDGE_PIXELS)


def _under_hud(cx: int, cy: int) -> bool:
    return any(x0 <= cx < x1 and y0 <= cy < y1 for x0, y0, x1, y1 in STAGE_HUD_BOXES)


def _stage_shaped(area: int, w: int, h: int) -> bool:
    if not (STAGE_AREA_MIN <= area <= STAGE_AREA_MAX):
        return False
    if w > STAGE_WIDTH_MAX or h > STAGE_HEIGHT_MAX or h <= 0:
        return False
    return STAGE_ASPECT_MIN <= w / h <= STAGE_ASPECT_MAX


def _covered_shaped(area: int, w: int, h: int) -> bool:
    if not (STAGE_AREA_MIN <= area <= STAGE_AREA_MAX):
        return False
    if w > STAGE_WIDTH_MAX or h > STAGE_HEIGHT_MAX or h <= 0:
        return False
    return COVERED_ASPECT_MIN <= w / h <= COVERED_ASPECT_MAX


def find_stages(frame_rgb: np.ndarray) -> list[StagePatch]:
    """Return every red patch that could be the stage's top, largest first."""
    frame_1080 = _scale_frame(frame_rgb)
    fh, fw = frame_1080.shape[:2]
    mask = _red_mask(frame_1080).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN,  np.ones((5, 5),  np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    n, _labels, stats, centroids = cv2.connectedComponentsWithStats(mask)
    patches: list[StagePatch] = []
    for i in range(1, n):
        x    = int(stats[i][cv2.CC_STAT_LEFT])
        y    = int(stats[i][cv2.CC_STAT_TOP])
        area = int(stats[i][cv2.CC_STAT_AREA])
        pw   = int(stats[i][cv2.CC_STAT_WIDTH])
        ph   = int(stats[i][cv2.CC_STAT_HEIGHT])
        if not _covered_shaped(area, pw, ph):
            continue
        cx, cy = int(centroids[i][0]), int(centroids[i][1])
        cut = _touches_edge(x, y, pw, ph, fw, fh) or _under_hud(cx, cy)
        patches.append(StagePatch((cx, cy), area, cut, _stage_shaped(area, pw, ph)))
    patches.sort(key=lambda p: -p.area)
    return patches


def pick_stage(
    candidates: list[StagePatch],
    near: tuple[int, int] | None = None,
) -> tuple[int, int] | None:
    if not candidates:
        return None
    if near is not None:
        return min(candidates, key=lambda p: _dist2(p.centre, near)).centre
    whole = [p for p in candidates if not p.cut]
    whole.sort(key=lambda p: not p.shaped)
    return whole[0].centre if whole else None


def find_stage(
    frame_rgb: np.ndarray,
    near: tuple[int, int] | None = None,
) -> tuple[int, int] | None:
    return pick_stage(find_stages(frame_rgb), near)


# ---------------------------------------------------------------------------
# Scene-shift measurement (phase correlate on 1/4-size play area crop)
# ---------------------------------------------------------------------------

def scene_offset(before_rgb: np.ndarray, after_rgb: np.ndarray) -> tuple[float, float]:
    """dx, dy the scene shifted between two client frames (1080 reference)."""
    b1 = _scale_frame(before_rgb)
    b2 = _scale_frame(after_rgb)
    x0, y0, x1, y1 = VIEW_BOX
    crops = []
    for frame in (b1, b2):
        crop = frame[y0:y1, x0:x1]
        grey = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
        small = cv2.resize(grey, ((x1 - x0) // 4, (y1 - y0) // 4))
        crops.append(np.float32(small))
    win = cv2.createHanningWindow((crops[0].shape[1], crops[0].shape[0]), cv2.CV_32F)
    (dx, dy), _ = cv2.phaseCorrelate(crops[0], crops[1], win)
    return 4.0 * dx, 4.0 * dy


# ---------------------------------------------------------------------------
# Step planning
# ---------------------------------------------------------------------------

def _dist(a: tuple[int, int], b: tuple[int, int]) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def _dist2(a: tuple, b: tuple) -> float:
    return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2


def plan_move(
    stage: tuple[int, int],
    target: tuple[int, int] = STAGE_TARGET,
    diagonal: bool = True,
) -> WalkStep | None:
    """Return a WalkStep (one or two keys) that moves the stage toward target."""
    dx = stage[0] - target[0]
    dy = stage[1] - target[1]
    if _dist(stage, target) <= ARRIVED_DISTANCE:
        return None
    x_key = "a" if dx < 0 else "d"
    y_key = "s" if dy > 0 else "w"
    x_time = abs(dx) / PIXELS_PER_SECOND_X
    y_time = abs(dy) / PIXELS_PER_SECOND_Y
    if diagonal and x_time >= MIN_STEP_SECONDS and y_time >= MIN_STEP_SECONDS:
        scale = min(1.0, MAX_STEP_SECONDS / max(x_time, y_time))
        keys = (x_key, y_key)
        secs = round(max(x_time, y_time) * scale, 3)
    else:
        # Single-axis step: whichever takes longer proportionally.
        if x_time / PIXELS_PER_SECOND_X >= y_time / PIXELS_PER_SECOND_Y:
            keys = (x_key,)
            secs = round(min(MAX_STEP_SECONDS, max(MIN_STEP_SECONDS, x_time)), 3)
        else:
            keys = (y_key,)
            secs = round(min(MAX_STEP_SECONDS, max(MIN_STEP_SECONDS, y_time)), 3)
    return WalkStep(keys=keys, seconds=secs)


def predict_position(
    pos: tuple[int, int],
    step: WalkStep,
) -> tuple[int, int]:
    """Where a ground point ends up after step (camera pans with character)."""
    dx, dy = 0.0, 0.0
    for k in step.keys:
        if k == "a":
            dx += PIXELS_PER_SECOND_X * step.seconds
        elif k == "d":
            dx -= PIXELS_PER_SECOND_X * step.seconds
        elif k == "w":
            dy += PIXELS_PER_SECOND_Y * step.seconds
        elif k == "s":
            dy -= PIXELS_PER_SECOND_Y * step.seconds
    return (round(pos[0] + dx), round(pos[1] + dy))


# ---------------------------------------------------------------------------
# Minimap-based stage direction detection
# ---------------------------------------------------------------------------

# Crop of the expanded minimap (1920×1080 reference).
MINIMAP_REGION = (0, 0, 450, 420)
# Center of the expanded map = character's position on the map.
MINIMAP_CENTER = (207, 185)
# Area range for the small red ✕ on the minimap.
MINIMAP_STAGE_AREA_MIN = 15
MINIMAP_STAGE_AREA_MAX = 2000
# Minimap pixels: stage this close to center means already arrived.
MINIMAP_ARRIVED_PX = 12


def find_minimap_direction(frame_rgb: np.ndarray) -> tuple[float, float] | None:
    """Return unit vector (dx, dy) from character toward stage on the minimap.

    Call with a screenshot taken while the expanded minimap is open.
      dx > 0  → stage is to the right of character → walk D
      dy > 0  → stage is below character           → walk S
    Returns (0.0, 0.0) if already on the stage, None if not found.
    """
    f1080 = _scale_frame(frame_rgb)
    x0, y0, x1, y1 = MINIMAP_REGION
    crop = f1080[y0:y1, x0:x1]

    # Same red mask as find_stages but tuned for the small ✕ marker.
    mask = _red_mask(crop).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))

    n, _labels, stats, centroids = cv2.connectedComponentsWithStats(mask)
    best_centre: tuple[int, int] | None = None
    best_area = 0
    for i in range(1, n):
        area = int(stats[i][cv2.CC_STAT_AREA])
        if MINIMAP_STAGE_AREA_MIN <= area <= MINIMAP_STAGE_AREA_MAX and area > best_area:
            best_area = area
            best_centre = (int(centroids[i][0]), int(centroids[i][1]))

    if best_centre is None:
        return None

    cx, cy = MINIMAP_CENTER
    dx = float(best_centre[0] - cx)
    dy = float(best_centre[1] - cy)
    dist = (dx ** 2 + dy ** 2) ** 0.5
    if dist < MINIMAP_ARRIVED_PX:
        return (0.0, 0.0)
    return (dx / dist, dy / dist)


# ---------------------------------------------------------------------------
# Scale helpers (client → 1080 reference and back)
# ---------------------------------------------------------------------------

def to_ref(pt: tuple[int, int], cw: int, ch: int) -> tuple[int, int]:
    return (round(pt[0] * REF_W / cw), round(pt[1] * REF_H / ch))


def from_ref(pt: tuple[int, int], cw: int, ch: int) -> tuple[int, int]:
    return (round(pt[0] * cw / REF_W), round(pt[1] * ch / REF_H))


# ---------------------------------------------------------------------------
# High-level walk loop
# ---------------------------------------------------------------------------

def walk_to_stage(
    *,
    grab: Callable[[], Any],           # () -> PIL Image (client size)
    hold_keys: Callable[[WalkStep], bool],  # sends the keys, returns True on success
    pre_battle_visible: Callable[[], bool],
    reset_position: Callable[[], bool] | None = None,
    max_steps: int = WALK_MAX_STEPS,
    resets: int = RESETS_PER_WALK,
) -> WalkResult:
    """Walk the character onto the PVP stage using WASD.

    Callbacks:
      grab()               — take a screenshot; returns a PIL Image.
      hold_keys(step)      — press step.keys for step.seconds; True if sent.
      pre_battle_visible() — True when the pre-battle/auto-battle screen is up.
      reset_position()     — press the game's 定位修正; True if pressed.
    """
    history: list[str] = []

    def note(msg: str) -> None:
        history.append(msg)

    def frame_rgb(image) -> np.ndarray:
        import numpy as _np
        return _np.asarray(image.convert("RGB"))

    # ------ initial reset ------
    resets_left = resets
    if reset_position and resets_left > 0:
        if reset_position():
            resets_left -= 1
            note("reset:start")
            time.sleep(1.5)

    if pre_battle_visible():
        return WalkResult(True, "pre_battle", 0, history)

    # Moving-camera walk loop (YES-BD2 stage_walk.py logic, independently
    # reimplemented).
    #
    # The PVP hub camera follows the character.  Walking left ('a') shifts the
    # scene right on screen (+dx), so the stage — a fixed world object — also
    # moves right.  scene_offset() (phase correlation) measures this shift
    # frame-to-frame; `expected` tracks where the stage should appear next.
    # If the scene did not move after a step the character is blocked.
    expected: tuple[int, int] | None = None
    last_step: WalkStep | None = None
    last_seen: tuple[int, int] | None = None
    last_frame: np.ndarray | None = None
    diagonal = True
    diagonal_misses = 0
    missing = 0
    blocked = 0
    ignore: list[tuple[int, int]] = []
    best_dist: float | None = None
    since_best = 0

    for step_index in range(1, max_steps + 1):
        if pre_battle_visible():
            return WalkResult(True, "pre_battle", step_index, history)

        img = grab()
        cur_frame = frame_rgb(img)

        # ---- measure scene shift since last step ----
        if last_step is not None and last_frame is not None:
            dx, dy = scene_offset(last_frame, cur_frame)
            moved = (dx ** 2 + dy ** 2) ** 0.5
            # Shift the ignore list with the scene.
            ignore = [(round(x + dx), round(y + dy)) for x, y in ignore]
            # Predict where the stage is now based on measured scene shift.
            if last_seen is not None:
                expected = (round(last_seen[0] + dx), round(last_seen[1] + dy))
            if moved < VIEW_MOVED_PIXELS:
                blocked += 1
                note(f"{step_index}:blocked({blocked}),scene_still(moved={moved:.1f})")
            else:
                # Check diagonal sanity: both axes should shift for two-key steps.
                if diagonal and len(last_step.keys) == 2:
                    if not (abs(dx) > 5 and abs(dy) > 5):
                        diagonal_misses += 1
                        if diagonal_misses >= 2:
                            diagonal = False
                            note(f"{step_index}:diagonal_off")
                blocked = 0
                note(f"{step_index}:moved({dx:.0f},{dy:.0f})")
        last_frame = cur_frame

        # ---- find the stage in this frame ----
        # find_stages() scales internally to 1080 reference.
        # Do NOT call to_ref() on its output — that would double-scale.
        candidates = find_stages(cur_frame)
        stage_ref = pick_stage(candidates, expected)

        # Reject a red patch that jumped too far from where it should be
        # (probably the bar's red carpet cutting in).
        if stage_ref is not None and expected is not None:
            if _dist(stage_ref, expected) > STAGE_JUMP_LIMIT:
                note(f"{step_index}:jump({stage_ref},exp={expected})")
                stage_ref = None

        # Reject patches we've already failed to reach.
        if stage_ref is not None:
            for ign in ignore:
                if _dist(stage_ref, ign) < 60:
                    stage_ref = None
                    break

        # Abandon a patch the character is visibly blocked on.
        if (stage_ref is not None and blocked >= 4
                and _dist(stage_ref, STAGE_TARGET) > STAGE_HIDDEN_NEAR):
            note(f"{step_index}:blocked_ignore({stage_ref})")
            ignore.append(stage_ref)
            stage_ref, expected, best_dist, since_best, blocked = None, None, None, 0, 0
            last_step = None

        # ---- handle near-but-hidden: party standing on stage ----
        if (stage_ref is None and expected is not None
                and _dist(expected, STAGE_TARGET) <= STAGE_HIDDEN_NEAR):
            note(f"{step_index}:nudge(hidden)")
            for nk, ns in NUDGE_SEQUENCE:
                if pre_battle_visible():
                    return WalkResult(True, "pre_battle", step_index, history)
                hold_keys(WalkStep((nk,), ns))
                time.sleep(0.6)
            if pre_battle_visible():
                return WalkResult(True, "pre_battle", step_index, history)
            expected, last_step = None, None
            continue

        # ---- no stage found ----
        if stage_ref is None:
            missing += 1
            note(f"{step_index}:missing({missing})")
            if resets_left > 0 and (last_step is None or missing >= 2):
                if reset_position and reset_position():
                    resets_left -= 1
                    time.sleep(1.5)
                    note(f"{step_index}:reset(missing)")
                    expected, last_step, missing, best_dist, since_best = None, None, 0, None, 0
                    last_frame = None
                    continue
            if missing >= 3:
                note(f"{step_index}:stage_not_found")
                return WalkResult(False, "stage_not_found", step_index, history)
            if last_step is not None:
                back = WalkStep(
                    tuple(OPPOSITE[k] for k in last_step.keys),
                    last_step.seconds,
                )
                note(f"{step_index}:back")
                if not hold_keys(back):
                    return WalkResult(False, "hold_keys_failed", step_index, history)
                expected = predict_position(expected, back) if expected else None
                last_step, last_seen = back, None
            else:
                time.sleep(0.5)
            continue
        missing = 0

        # ---- progress check ----
        d = _dist(stage_ref, STAGE_TARGET)
        if best_dist is None or d < best_dist - STAGE_PROGRESS_PIXELS:
            best_dist, since_best = d, 0
        elif d > STAGE_HIDDEN_NEAR:
            since_best += 1
        if since_best >= STAGE_NO_PROGRESS_STEPS:
            note(f"{step_index}:no_progress({stage_ref})")
            if resets_left > 0:
                if reset_position and reset_position():
                    resets_left -= 1
                    time.sleep(1.5)
                    note(f"{step_index}:reset(no_progress)")
                expected, last_step, missing, best_dist, since_best = None, None, 0, None, 0
                last_frame = None
                continue
            ignore.append(stage_ref)
            expected, last_step, best_dist, since_best = None, None, None, 0
            continue

        # ---- plan and execute step ----
        step = plan_move(stage_ref, STAGE_TARGET, diagonal=diagonal)
        if step is None:
            # Arrived: nudge onto the stage centre.
            note(f"{step_index}:arrived({stage_ref})")
            for nk, ns in NUDGE_SEQUENCE:
                if pre_battle_visible():
                    return WalkResult(True, "pre_battle", step_index, history, stage_ref)
                hold_keys(WalkStep((nk,), ns))
                time.sleep(0.6)
            if pre_battle_visible():
                return WalkResult(True, "pre_battle", step_index, history, stage_ref)
            note(f"{step_index}:stood_no_open({stage_ref})")
            ignore.append(stage_ref)
            if resets_left > 0 and reset_position and reset_position():
                resets_left -= 1
                time.sleep(1.5)
                note(f"{step_index}:reset(stood_no_open)")
            expected, last_step, missing, best_dist, since_best = None, None, 0, None, 0
            last_frame = None
            continue

        if blocked and len(step.keys) > 1:
            k = step.keys[blocked % len(step.keys)]
            step = WalkStep((k,), step.seconds)

        note(f"{step_index}:walk{list(step.keys)}x{step.seconds}s,stage@{stage_ref}")
        if not hold_keys(step):
            return WalkResult(False, "hold_keys_failed", step_index, history, stage_ref)
        last_step = step
        last_seen = stage_ref
        expected = predict_position(stage_ref, step)

    # Exhausted steps — final nudge.
    for nk, ns in NUDGE_SEQUENCE:
        if pre_battle_visible():
            return WalkResult(True, "pre_battle", max_steps, history)
        hold_keys(WalkStep((nk,), ns))
        time.sleep(0.6)
    if pre_battle_visible():
        return WalkResult(True, "pre_battle", max_steps, history)
    return WalkResult(False, "max_steps", max_steps, history)
