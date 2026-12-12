"""Run one collection pass with the known readout quirks patched out.

Measured 2026-12-07 on 剧情5 (安全亚拉里克城, 2560x1476):

* slot 1 (探查) is reported ~33 px above its real centre, so a press at the
  computed centre lands on the rim and never registers. The real icon centre
  is at (0.8203, 0.9485) of the client area.
* ``_skill_find_anchor`` occasionally folds the golden group button to the
  wrong index and reports ``selected_group`` 1 or 3 while group 2 is on
  screen, which makes ``collect_map_bd2`` click the group button and switch
  away from the taught layout.

Added 2026-12-10 (剧情16 entry): when group 2 is already active the group
button loses its gold highlight, and the detector latched onto a half-size
gold blob nearby (radius 17.8 vs the real 33.8), which shifted every slot
centre by 50-90 px. The anchor is therefore validated against the client
scale and, when it is missing or the wrong size, replaced by the button's
fixed ratio position (0.9102, 0.9383 of the client area, pitch reference
1536x864).

All patches are local to this script; server.py is only read.
"""
from __future__ import annotations

import ctypes
import json
import sys
import time

sys.path.insert(0, ".")

try:  # DPI awareness first, otherwise the client area is reported 2x small
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:  # pragma: no cover
    pass

import pyautogui  # noqa: E402

import server  # noqa: E402

SLOT1_CENTRE = (0.8203, 0.9485)
GROUP2_RATIO = (0.9102, 0.9383)

_orig_anchor = server._skill_find_anchor


def _anchor_group2(rgb, width, height):
    anchor = _orig_anchor(rgb, width, height)
    sx = width / server.SKILL_REF_W
    if not anchor or abs(anchor["scale"] - sx) > 0.30 * sx:
        anchor = {
            "x": width * GROUP2_RATIO[0],
            "y": height * GROUP2_RATIO[1],
            "radius": server.SKILL_GROUP_RADIUS_REF * sx,
            "scale": sx,
            "selected_group": 2,
            "distance": 0.0,
            "source": "ratio_fallback",
        }
    anchor["selected_group"] = 2
    return anchor


_orig_press = server._collect_press


def _press(ctx, states, slot):
    if slot == 1:
        entry = next((s for s in states["skills"] if s["slot"] == 1), None)
        if entry is None or not entry["clickable"]:
            return {"slot": 1, "pressed": False, "reason": "not_clickable"}
        pyautogui.click(
            ctx["left"] + int(ctx["width"] * SLOT1_CENTRE[0]),
            ctx["top"] + int(ctx["height"] * SLOT1_CENTRE[1]),
        )
        time.sleep(0.6)
        return {"slot": 1, "pressed": True, "attempts": 1, "clicked": "fixed_centre"}
    return _orig_press(ctx, states, slot)


server._skill_find_anchor = _anchor_group2
server._collect_press = _press

if __name__ == "__main__":
    timeout = float(sys.argv[1]) if len(sys.argv) > 1 else 300.0
    result = server.collect_map_bd2(timeout=timeout)
    print(json.dumps(result, ensure_ascii=False, indent=1))
