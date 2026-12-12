"""Bounded state machine for reading the five holy-stone counts (taught 2026-12-05).

Pure decision logic. The MCP layer supplies observations (OCR boxes with
client-relative positions plus the five parsed stone readings) and performs
every click, so this module can be tested offline without a game window.

Screen chain: front page -> `快速狩猎` icon at the upper right -> the hunt page
(default landing is 君主之墓) -> the 4th tab in the left column, `圣石洞穴`
-> the page title becomes `圣石洞穴` and the upper-right corner lists five
counts in a FIXED order: 火 / 水 / 风 / 光 / 暗 (red / blue / green / white /
purple gems).

The counts column is NOT aligned with the left-hand cave list, so the attribute
of each row is decided by its gem colour, never by row y position.
"""
from __future__ import annotations

import time

# Per-action waiting budget, in seconds. One OCR read of the left column costs
# roughly 1.4-2.1 s on a 2560x1476 client, so each step is budgeted generously.
BUDGETS = {
    "open_hunt": 22.0,
    "open_stones": 20.0,
}

# 快速狩猎 may need a second click if the first lands during a transition.
LIMITS = {
    "open_hunt": 2,
    "open_stones": 3,
}

FRONT_MARKERS = ("我的小屋", "好友", "公会")
HUNT_MARKERS = ("狩猎场", "金币", "史莱姆")
STONE_TAB = "圣石洞穴"

# A box that reads 圣石洞穴 above this fraction of the client height is the
# page TITLE; the same word further down is the left-column TAB.
TITLE_MAX_Y = 0.12

COLOR_ATTR = {
    "red": "火",
    "blue": "水",
    "green": "风",
    "white": "光",
    "purple": "暗",
}

ATTR_ORDER = ("火", "水", "风", "光", "暗")


def norm(text) -> str:
    return "".join(str(text).lower().split())


def _has(items, marker, max_extra: int = 2) -> bool:
    """Box-level match: a marker buried in a long line is not a page label."""
    key = norm(marker)
    for text in items:
        if key in text and len(text) <= len(key) + max_extra:
            return True
    return False


def classify(boxes, height: float) -> str:
    """Identify front / hunt / stone / unknown from left-column OCR boxes.

    Only the left part of the screen is read (title + the four tabs), which is
    enough for all three pages and keeps a single cheap OCR per frame.
    """
    items = [(norm(box.get("raw", "")), float(box.get("cy", 0.0)) / max(1.0, height))
             for box in boxes]
    for text, y in items:
        if text == norm(STONE_TAB) and y < TITLE_MAX_Y:
            return "stone"
    if _has([text for text, _ in items], "狩猎场"):
        return "hunt"
    if _has([text for text, _ in items], FRONT_MARKERS[0]) or _has(
        [text for text, _ in items], FRONT_MARKERS[1]
    ):
        return "front"
    return "unknown"


def find_tab(boxes, height: float):
    """Return the click point (client-relative) of the 圣石洞穴 left-column tab."""
    for box in boxes:
        if norm(box.get("raw", "")) != norm(STONE_TAB):
            continue
        y = float(box.get("cy", 0.0)) / max(1.0, height)
        if TITLE_MAX_Y <= y <= 0.55:
            return [round(float(box["cx"]), 1), round(float(box["cy"]), 1)]
    return None


def pick_least(stones):
    """Return the stone with the smallest count.

    `stones` is a list of {"color": ..., "count": ...} already parsed from the
    upper-right column. Unrecognised colours are kept for reporting but skipped
    when choosing the minimum.
    """
    usable = [s for s in stones if s.get("color") in COLOR_ATTR and s.get("count") is not None]
    if not usable:
        return None
    return min(usable, key=lambda s: s["count"])


class StoneLeastFlow:
    def __init__(self, observe, act, *, clock=time.monotonic,
                 pause=time.sleep, timeout: float = 120.0):
        self.observe = observe
        self.act = act
        self.clock = clock
        self.pause = pause
        self.timeout = min(max(float(timeout), 30.0), 240.0)

    def run(self) -> dict:
        started = self.clock()
        deadline = started + self.timeout
        steps: list[str] = []
        counts: dict[str, int] = {}
        grace = started + 20.0          # loading frames before the first action
        settle = 0.0                   # let an animation start before re-reading
        stage = "initial"
        last: dict = {}
        stones = None

        def out(ok: bool, reason: str) -> dict:
            least = pick_least(stones or [])
            return {
                "ok": ok,
                "reason": reason,
                "stage": stage,
                "steps": steps,
                "attempts": counts,
                "elapsed": round(self.clock() - started, 2),
                "stones": stones,
                "least": least,
                "attribute": (COLOR_ATTR.get(least["color"]) if least else None),
                "count": (least["count"] if least else None),
                "state": last,
            }

        try:
            for _ in range(48):
                now = self.clock()
                if now >= deadline:
                    return out(False, "timeout")
                if now < settle:
                    self.pause(min(0.25, max(0.0, settle - now)))
                    continue

                obs = self.observe()
                last = {key: obs.get(key) for key in ("page", "client_size")}
                stage = obs.get("page", "unknown")

                if stage == "stone":
                    stones = obs.get("stones")
                    if stones and len(stones) >= 5:
                        return out(True, "stone_counts_read")
                    # The page may still be drawing its HUD; retry a few times.
                    if counts.get("read_stones", 0) >= 4:
                        return out(False, "counts_unreadable")
                    counts["read_stones"] = counts.get("read_stones", 0) + 1
                    settle = min(deadline, self.clock() + 1.0)
                    continue

                action = obs.get("action") or {"kind": "wait"}
                if action["kind"] == "wait":
                    if self.clock() >= grace:
                        return out(False, obs.get("reason", "unrecognized_page"))
                    self.pause(min(0.3, max(0.0, deadline - self.clock())))
                    continue

                tag = action.get("tag", action["kind"])
                if counts.get(tag, 0) >= LIMITS.get(tag, 1):
                    if self.clock() >= grace:
                        return out(False, f"{stage}_did_not_advance")
                    self.pause(min(0.3, max(0.0, deadline - self.clock())))
                    continue

                counts[tag] = counts.get(tag, 0) + 1
                result = self.act(action)
                if isinstance(result, dict) and not result.get("performed", True):
                    # Input guard refused a stale page verdict: no click was
                    # sent, so it must not consume the one-shot action quota.
                    counts[tag] = max(0, counts[tag] - 1)
                    steps.append(f"{tag}:skipped({result.get('reason')})")
                    settle = min(deadline, self.clock() + 0.8)
                    continue
                steps.append(tag)
                grace = min(deadline, self.clock() + BUDGETS.get(tag, 15.0))
                settle = min(deadline, self.clock() + 1.2)
            return out(False, "step_limit")
        except Exception as exc:
            failed = out(False, "stone_read_failed")
            failed["message"] = str(exc)
            return failed
