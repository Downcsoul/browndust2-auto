"""Field collection run (跑图收菜) state machine, extracted from server.py.

Implements:
- Fast zero-OCR teleport map navigation and millisecond skill polling
- M-region-map 3-branch off-pad recovery (safe / hunting autowalk vs normal battle slot-5)
- Cyclic teleport-map scanning and inn-exclusion town disambiguation
"""
from __future__ import annotations

import os
import time
from typing import Any

import win_input

_SRV_CACHE = None


def _srv():
    global _SRV_CACHE
    if _SRV_CACHE is None:
        import server as _server_mod

        _SRV_CACHE = _server_mod
    return _SRV_CACHE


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
# Measured 2026-12-07 on 剧情5: the slot-1 centroid that _srv()._skill_analyse reports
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
COLLECT_NON_TOWN_KEYWORDS = ("旅馆", "酒馆", "宿屋", "客栈", "救护站", "医务室", "休息室", "保健室")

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
            _srv()._skill_find_anchor(rgb, ctx["width"], ctx["height"]) is not None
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
        anchor = _srv()._skill_find_anchor(rgb, ctx["width"], ctx["height"])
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
        f_icon = _srv()._teleport_f_read(rgb, ctx["width"], ctx["height"], anchor)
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
        cast = _srv().cast_teleport_skill_bd2(slot=COLLECT_SLOT_TELEPORT)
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
    hwnd, _pid = _srv()._find_game_window()
    _srv()._focus_game(hwnd)
    left, top, width, height = _srv()._client_bounds(hwnd)
    return {"hwnd": hwnd, "left": left, "top": top, "width": width, "height": height}


def _collect_grab(ctx: dict[str, Any]):
    import numpy as np

    img = _srv()._grab_client(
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
    for box in _srv()._cassette_ocr(crop, origin=(x0, y0), scale=COLLECT_SEARCH_OCR_SCALE, border=8):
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
    anchor = _srv()._skill_find_anchor(rgb, ctx["width"], ctx["height"])
    if anchor is None:
        return {"ok": False, "reason": "skill_bar_not_visible", "image": img}
    states = _srv()._skill_analyse(rgb, ctx["width"], ctx["height"], anchor)
    states["image"] = img
    states["anchor_obj"] = anchor
    states["on_pad"] = bool(
        _srv()._teleport_f_read(rgb, ctx["width"], ctx["height"], anchor)["is_hand"]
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
    boxes = _srv()._cassette_ocr(crop, origin=(x0, y0), scale=2.0, border=0)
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

    Handles both intact gold rings (Story 5 ``安全 亚拉里克城``) and broken/fragmented
    gold rings (Story 12 ``安全 埃克夏城``, where the ring splits into thin arcs plus
    the amber pointer above it, causing raw connected components to drop every arc).
    Uses a combined HSV + RGB gold mask, morphologically closes/dilates nearby arcs
    into one component, validates against the raw gold pixel count, and nudges the
    click centre slightly downward when the top pointer makes the bbox taller than
    wide. Returns ``None`` when no ring-sized gold target is present.
    """
    import cv2
    import numpy as np

    _img, rgb = _collect_grab(ctx)
    width, height = ctx["width"], ctx["height"]
    scale = height / 1440.0
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    r = rgb[:, :, 0].astype(np.int16)
    g = rgb[:, :, 1].astype(np.int16)
    b = rgb[:, :, 2].astype(np.int16)
    hsv_gold = (
        (hsv[:, :, 0] >= 12) & (hsv[:, :, 0] <= 45)
        & (hsv[:, :, 1] > 110) & (hsv[:, :, 2] > 150)
    )
    rgb_gold = (r > 150) & (g > 110) & (b < 120) & ((r - b) > 60)
    raw_mask = (hsv_gold | rgb_gold).astype(np.uint8)
    raw_mask[: int(height * 0.10), :] = 0
    raw_mask[int(height * 0.86):, :] = 0
    raw_mask[:, : int(width * 0.18)] = 0
    raw_mask[:, int(width * 0.82):] = 0

    # Dilate to fuse fragmented arcs of a broken gold ring (gaps up to ~32 px at 1440p).
    k = max(9, int(round(33 * scale)) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    fused = cv2.dilate(raw_mask, kernel, iterations=1)

    count, _labels, stats, _centers = cv2.connectedComponentsWithStats(fused)
    min_raw_area = int(round(250 * scale * scale))
    max_raw_area = int(round(45000 * scale * scale))
    best = None
    for i in range(1, count):
        x, y, bw, bh, _fused_area = [int(v) for v in stats[i]]
        # Recover tight bbox of the underlying raw gold pixels inside this cluster.
        sub = raw_mask[y : y + bh, x : x + bw]
        raw_area = int(np.count_nonzero(sub))
        if not (min_raw_area <= raw_area <= max_raw_area):
            continue
        ys, xs = np.nonzero(sub)
        rx0, rx1 = x + int(xs.min()), x + int(xs.max())
        ry0, ry1 = y + int(ys.min()), y + int(ys.max())
        rbw, rbh = max(1, rx1 - rx0 + 1), max(1, ry1 - ry0 + 1)
        if not (0.50 <= rbw / rbh <= 1.95):
            continue
        radius = float((rbw + rbh) / 4.0)
        if not (20.0 * scale <= radius <= 140.0 * scale):
            continue
        cx = (rx0 + rx1) / 2.0
        cy = (ry0 + ry1) / 2.0
        # The amber pointer sits above the ring, pulling the bbox centre slightly up;
        # nudge downward toward the ring centre (measured +10 px on 2560x1440 Story 12).
        if rbh > rbw:
            cy += min(12.0 * scale, (rbh - rbw) * 0.38)
        if best is None or raw_area > best["area"]:
            best = {
                "area": raw_area,
                "radius": round(radius, 1),
                "bbox": [rx0, ry0, rx1, ry1],
                "center": {
                    "x": int(round(cx)),
                    "y": int(round(cy)),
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
        result = _srv().teleport_map_go_bd2(index=1)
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
        title = _srv()._teleport_map_text(
            img, ctx["width"], ctx["height"], _srv().TELEPORT_MAP_TITLE_REGION
        )
        if "移动魔法阵" not in title:
            # Wait out black fade-out / fade-in frames before checking on_pad,
            # matching _srv().teleport_map_go_bd2 (avoids town_not_on_circle false negatives).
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


def _collect_settle_on_pad(ctx: dict[str, Any], wait_seconds: float = 2.0) -> dict[str, Any]:
    """Confirm the party is on the teleport circle; walk only if truly off-pad.

    Skill cast animations (探查 / 吸收 / 召集 / 制服) briefly hide the F hand icon
    for 0.5-1.8 s while the party never moved. Poll for ``wait_seconds`` first
    before sending any WASD input so we never walk off a circle we are already
    standing on (caught live on Story 13 Battle I, 2026-12-30).
    """
    if _collect_on_pad(ctx):
        return {"on_pad": True, "walked": False}
    wait_end = time.monotonic() + max(0.0, float(wait_seconds))
    while time.monotonic() < wait_end:
        time.sleep(0.15)
        if _collect_on_pad(ctx):
            return {"on_pad": True, "walked": False, "waited_for_f": True}
    for keys in (["w"], ["s"], ["a"], ["d"]):
        walked = _srv().walk_onto_teleport_circle_bd2(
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


def _collect_sanitize(value: Any) -> Any:
    """Strip internal keys (e.g. `_footer_sig`) and non-JSON types before MCP serialization."""
    if isinstance(value, dict):
        return {
            str(k): _collect_sanitize(v)
            for k, v in value.items()
            if not str(k).startswith("_")
        }
    if isinstance(value, (list, tuple)):
        return [_collect_sanitize(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    # Avoid leaking numpy.ndarray / PIL.Image into FastMCP JSON serializer.
    if hasattr(value, "tolist") and hasattr(value, "shape"):
        return f"<ndarray shape={getattr(value, 'shape', None)}>"
    return str(value)


def _collect_wait_skills(
    ctx: dict[str, Any], *, timeout: float = 3.0, with_search: bool = False
) -> dict[str, Any]:
    """Poll briefly for the field skill bar to stabilize right after a map travel."""
    last = _collect_skills(ctx, with_search=with_search)
    if last.get("ok"):
        return last
    deadline = time.monotonic() + max(0.2, float(timeout))
    while time.monotonic() < deadline:
        time.sleep(0.12)
        last = _collect_skills(ctx, with_search=with_search)
        if last.get("ok"):
            return last
    return last


def _collect_ensure_search(ctx: dict[str, Any]) -> dict[str, Any]:
    """Make sure 探查 (slot 1) is running; 吸收 must not be pressed without it.

    Unlike slots 2/3/4, 探查 stays bright with a countdown when active and
    clicking it a second time toggles it OFF. Never route slot 1 through
    ``_collect_press`` (which retries until dark and can toggle 探查 back off).
    """
    states = _collect_wait_skills(ctx, timeout=3.0, with_search=True)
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
    state = _srv()._teleport_map_state(img, ctx["width"], ctx["height"], with_markers=True)
    state["title"] = _srv()._teleport_map_text(
        img, ctx["width"], ctx["height"], _srv().TELEPORT_MAP_TITLE_REGION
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
        title = _srv()._teleport_map_text(img, ctx["width"], ctx["height"], _srv().TELEPORT_MAP_TITLE_REGION)
        if "移动魔法阵" not in title:
            return {"ok": True, "title": title}
        time.sleep(0.5)
    return {"ok": False, "reason": "map_not_closed", "title": title}


def _collect_open_map(ctx: dict[str, Any], timeout: float = 12.0, tries: int = 2) -> dict[str, Any]:
    """Open the map from the circle, tolerating a click swallowed by an animation.

    ``_srv().open_teleport_map_bd2`` presses F exactly once, which is right for a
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
                cast = _srv().cast_teleport_skill_bd2(slot=COLLECT_SLOT_TELEPORT)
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
        last = _srv().open_teleport_map_bd2(timeout=timeout)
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
    if _srv()._skill_find_anchor(rgb, width, height) is not None:
        return False
    if _region_map_is_open(rgb, width, height):
        return False
    dashes = _srv()._teleport_map_dashes(img, width, height)
    if dashes["count"] < 2:
        return False
    prefix = _srv()._teleport_map_prefix(img, width, height)
    return prefix["colour"] in ("red", "green")


def _collect_page_fast(
    ctx: dict[str, Any], *, with_markers: bool = True, with_label: bool = False
) -> dict[str, Any]:
    """Read the open teleport map page in ~5 ms (zero OCR by default)."""
    import numpy as np

    img, rgb = _collect_grab(ctx)
    width, height = ctx["width"], ctx["height"]
    dashes = _srv()._teleport_map_dashes(img, width, height)
    prefix = _srv()._teleport_map_prefix(img, width, height)
    kind = {"red": "battle", "green": "safe"}.get(prefix["colour"], "unknown")
    markers = (
        _srv()._teleport_map_markers(img, width, height, with_numbers=False)
        if with_markers
        else []
    )
    # Compact footer pixel signature to detect page change even if pill index misreads.
    footer_sig = rgb[
        int(height * 0.885):int(height * 0.940):4,
        int(width * 0.30):int(width * 0.70):4,
    ].astype(np.int16)
    label = (
        _srv()._teleport_map_text(img, width, height, _srv().TELEPORT_MAP_FOOTER_REGION)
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

    anchor = _srv()._skill_find_anchor(rgb, ctx["width"], ctx["height"])
    if anchor is None:
        return {"ok": False, "reason": "skill_bar_not_visible"}
    f_icon = _srv()._teleport_f_read(rgb, ctx["width"], ctx["height"], anchor)
    if not f_icon["is_hand"]:
        # A recent skill cast can briefly hide the F icon; wait up to 1.8 s.
        wait_end = time.monotonic() + 1.8
        while time.monotonic() < wait_end:
            time.sleep(0.12)
            _i, rgb = _collect_grab(ctx)
            anchor = _srv()._skill_find_anchor(rgb, ctx["width"], ctx["height"])
            if anchor is None:
                continue
            f_icon = _srv()._teleport_f_read(rgb, ctx["width"], ctx["height"], anchor)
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
        if _srv()._skill_find_anchor(rgb, ctx["width"], ctx["height"]) is not None:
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
    deadline = time.monotonic() + 15.0
    retry_at = time.monotonic() + 2.2
    retried_click = False
    confirmed_modal = False
    lit_streak = 0
    while time.monotonic() < deadline:
        time.sleep(0.10)
        img, rgb = _collect_grab(ctx)
        # Handle `生成魔法阵` modal if it appears on a safe page.
        if not confirmed_modal and _srv()._teleport_confirm_dialog(img, ctx["width"], ctx["height"]):
            confirmed_modal = True
            win_input.click(
                ctx["left"] + int(ctx["width"] * 0.562),
                ctx["top"] + int(ctx["height"] * 0.593),
            )
            continue
        if _srv()._skill_find_anchor(rgb, ctx["width"], ctx["height"]) is not None:
            gray_p95 = float(np.percentile(rgb.mean(axis=2), 95))
            if gray_p95 >= 25.0:
                lit_streak += 1
                if lit_streak >= 2:
                    time.sleep(0.25)
                    return {
                        "ok": True,
                        "reason": "travelled",
                        "via": via,
                        "retried_click": retried_click,
                        "generated_circle": confirmed_modal,
                        "on_pad": _collect_on_pad(ctx),
                    }
            else:
                lit_streak = 0
            continue
        lit_streak = 0
        # If the teleport map is still open after 2.2 s, the first click was swallowed; retry once.
        if (
            not retried_click
            and not confirmed_modal
            and time.monotonic() >= retry_at
            and _collect_map_is_open_fast(img, rgb, ctx["width"], ctx["height"])
        ):
            retried_click = True
            win_input.click(ctx["left"] + pt["x"], ctx["top"] + pt["y"])
    return {"ok": False, "reason": "travel_not_confirmed", "via": via, "retried_click": retried_click}


def _collect_goto_town_fast(ctx: dict[str, Any], cur_page: dict[str, Any]) -> dict[str, Any]:
    """Turn to the safe town page (never an inn) using shortest cyclic path.

    Does NOT trust ``page_index == 1`` exclusively: on cassettes like Story 13
    (4 real pages), the pill row can misread 4 pages as 5 and page 1 as index 2.
    Therefore ANY page with green ``safe`` prefix is checked via one fast OCR
    call and accepted as soon as it is confirmed not to be an inn.
    """
    def _is_valid_town(p: dict[str, Any]) -> tuple[bool, str]:
        if p.get("page_kind") != "safe":
            return False, ""
        img, _rgb = _collect_grab(ctx)
        label = _srv()._teleport_map_text(img, ctx["width"], ctx["height"], _srv().TELEPORT_MAP_FOOTER_REGION)
        if _collect_is_inn_label(label):
            return False, label
        return True, label

    page = cur_page
    n = int(page.get("page_count") or 5)
    idx = int(page.get("page_index") or 0)
    if page.get("page_kind") == "safe":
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
            ok_town, label = _is_valid_town(page)
            if ok_town:
                page["page_label"] = label
                return {"ok": True, "page": page, "steps": step}
    return {"ok": False, "reason": "safe_page_not_found", "page": _collect_sanitize(page)}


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
        return _collect_sanitize(result)

    try:
        ctx = _collect_ctx()
    except _srv().GameWindowNotFound as exc:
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
    states = _collect_wait_skills(ctx, timeout=2.5, with_search=False)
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
            states = _collect_wait_skills(ctx, timeout=2.5, with_search=False)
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


