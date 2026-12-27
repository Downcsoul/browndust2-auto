"""Bounded state machine for the daily settlement page (taught 2026-12-05).

Pure decision logic. The MCP layer supplies observations (OCR boxes with
client-relative positions) and performs every click, so this module can be
tested offline without a game window.

Screen chain: front page -> the `每日结算` icon (left column, second group) ->
the settlement page, which lists 狩猎场 / 哥布林遗迹 / 史莱姆王国 / 圣石洞穴.
Each row has a title line (name + `N次`) and a difficulty line (`X·极难`) whose
right end carries the MIN / -10 / +10 / MAX pill buttons.

Two rows are raised to their maximum: 哥布林遗迹 and 圣石洞穴. The stone row is
configured through a modal (`圣石洞穴 设置`): difficulty tabs 中游 / 困难 / 极难
plus one radio per cave (火之洞穴 / 水之洞穴 / 风之洞穴 / 光明洞穴 / 黑暗洞穴).
The list only shows four rows at a time, so 黑暗洞穴 needs one upward drag.

While that modal is open the five holy-stone counts are listed at the far right
(火 / 水 / 风 / 光 / 暗 in a fixed vertical order), which is the same data
`find_least_stone_bd2` reads on the 圣石洞穴 page - so the least attribute can
be decided without leaving the settlement page.
"""
from __future__ import annotations

import time

ROW_NAMES = ("狩猎场", "哥布林遗迹", "史莱姆王国", "圣石洞穴")
GOBLIN = "哥布林遗迹"
STONE = "圣石洞穴"
HARD = "极难"

# Cave label -> attribute. The fifth cave is spelled 黑暗洞穴, not 暗之洞穴.
ATTR_OF_CAVE = {
    "火之洞穴": "火",
    "水之洞穴": "水",
    "风之洞穴": "风",
    "光明洞穴": "光",
    "黑暗洞穴": "暗",
}
CAVE_OF_ATTR = {value: key for key, value in ATTR_OF_CAVE.items()}
ATTR_ORDER = ("火", "水", "风", "光", "暗")
COLOR_ATTR = {"red": "火", "blue": "水", "green": "风", "white": "光", "purple": "暗"}
# Fixed vertical order of the five counts shown beside the modal.
HUD_COLORS = ("red", "blue", "green", "white", "purple")

BUDGETS = {
    "open_settlement": 20.0,
    "open_dialog": 12.0,
    "confirm_dialog": 12.0,
    "click_max": 6.0,
    "scroll_list": 6.0,
    "start_run": 20.0,
}
LIMITS = {
    "open_settlement": 2,
    "open_dialog": 3,
    # 确认 is clicked at most once per modal: a second click would land on the
    # settlement page behind it.
    "confirm_dialog": 1,
    "scroll_list": 3,
    "start_run": 1,
}
# A MAX click is repeated once to prove the row is pinned at its ceiling.
MAX_TRIES = 3


def norm(text) -> str:
    return "".join(str(text).lower().split())


def _row_of(text: str) -> str | None:
    key = norm(text)
    for name in ROW_NAMES:
        if key == norm(name):
            return name
    return None


def _cave_of(text: str) -> str | None:
    key = norm(text)
    for cave in ATTR_OF_CAVE:
        if key == norm(cave):
            return cave
    return None


def _difficulty_attr(text: str) -> str | None:
    """`风之洞穴·极难` -> 风 ; anything unparsable -> None."""
    head = str(text).split("·")[0]
    return ATTR_OF_CAVE.get(head.strip())


def _difficulty_level(text: str) -> str | None:
    """`风之洞穴·极难` -> 极难."""
    parts = str(text).split("·")
    return parts[1].strip() if len(parts) > 1 else None


def parse_rows(boxes, width: float, height: float) -> dict:
    """Group the settlement rows: {name: {title_y, diff_y, diff_text, attr}}."""
    items = []
    for box in boxes:
        items.append({
            "text": str(box.get("raw", "")).strip(),
            "x": float(box.get("cx", 0.0)) / max(1.0, width),
            "y": float(box.get("cy", 0.0)) / max(1.0, height),
        })
    rows: dict = {}
    for item in items:
        name = _row_of(item["text"])
        if name and name not in rows:
            rows[name] = {"title_y": item["y"], "diff_y": None, "diff_x": None,
                          "diff_text": None, "attr": None, "level": None}
    for name, row in rows.items():
        best = None
        for item in items:
            if "·" not in item["text"]:
                continue
            gap = item["y"] - row["title_y"]
            if 0.005 <= gap <= 0.070 and (best is None or gap < best[0]):
                best = (gap, item)
        if best:
            row["diff_y"] = best[1]["y"]
            row["diff_x"] = best[1]["x"]
            row["diff_text"] = best[1]["text"]
            row["attr"] = _difficulty_attr(best[1]["text"])
            row["level"] = _difficulty_level(best[1]["text"])
    return rows


def parse_buttons(boxes, width: float, height: float) -> list:
    """All MAX / MIN pill buttons as [{kind, x, y}] (client-relative)."""
    out = []
    for box in boxes:
        key = norm(box.get("raw", ""))
        if key in ("max", "min"):
            out.append({
                "kind": key,
                "x": float(box.get("cx", 0.0)) / max(1.0, width),
                "y": float(box.get("cy", 0.0)) / max(1.0, height),
            })
    return out


def nearest_button(buttons, y: float, kind: str = "max", tol: float = 0.030):
    pool = [b for b in buttons if b["kind"] == kind]
    if not pool:
        return None
    best = min(pool, key=lambda b: abs(b["y"] - y))
    return best if abs(best["y"] - y) <= tol else None


def parse_counts(boxes, height: float) -> list:
    """`30次` / `0次` -> [{count, y}]."""
    out = []
    for box in boxes:
        raw = str(box.get("raw", "")).replace(",", "").replace(" ", "")
        digits = "".join(ch for ch in raw if ch.isdigit())
        if not digits or "次" not in raw:
            continue
        out.append({
            "count": int(digits),
            "y": float(box.get("cy", 0.0)) / max(1.0, height),
        })
    return out


def nearest_count(counts, y: float, tol: float = 0.030):
    if not counts:
        return None
    best = min(counts, key=lambda c: abs(c["y"] - y))
    return best if abs(best["y"] - y) <= tol else None


def parse_dialog_rows(boxes, width: float, height: float) -> dict:
    """{cave_name: {x, y, attr}} for the four visible cave radios."""
    out = {}
    for box in boxes:
        cave = _cave_of(box.get("raw", ""))
        if not cave or cave in out:
            continue
        out[cave] = {
            "x": float(box.get("cx", 0.0)) / max(1.0, width),
            "y": float(box.get("cy", 0.0)) / max(1.0, height),
            "attr": ATTR_OF_CAVE[cave],
        }
    return out


def parse_hud_counts(boxes, height: float) -> list:
    """Five counts beside the modal, ordered top to bottom."""
    out = []
    for box in boxes:
        raw = str(box.get("raw", "")).replace(",", "").replace(" ", "")
        if len(raw) < 3 or not raw.isdigit():
            continue
        out.append({
            "count": int(raw),
            "y": float(box.get("cy", 0.0)) / max(1.0, height),
            "box": box,
        })
    out.sort(key=lambda item: item["y"])
    for index, item in enumerate(out[:5]):
        item["color"] = HUD_COLORS[index]
        item["attr"] = COLOR_ATTR[HUD_COLORS[index]]
    return out[:5]


def least_attribute(stones) -> str | None:
    usable = [s for s in stones or [] if s.get("attr") in ATTR_ORDER]
    if not usable:
        return None
    return min(usable, key=lambda s: s["count"])["attr"]


def normalize_attribute(value) -> str | None:
    """Accept 火 / 火之洞穴 / 火光 / none-ish input."""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in ("none", "auto", "least", "最少"):
        return None
    for attr in ATTR_ORDER:
        if attr in text:
            return attr
    return None


def pin_state(state: dict, count, tries: int = MAX_TRIES) -> str:
    """Decide whether a MAX row is pinned, needs another click, or is unstable.

    A click is only accepted as "at the ceiling" once the displayed count stops
    changing across two reads, so the ceiling itself never has to be known.
    """
    value = count["count"] if count else None
    # A settled row is never left at 0: an unchanged 0 means the click missed,
    # so it must not be mistaken for a ceiling.
    if state["tries"] and value is not None and value == state["seen"] and value > 0:
        return "maxed"
    if state["tries"] >= tries:
        return "unstable"
    state["tries"] += 1
    state["seen"] = value
    return "click"


class SettlementFlow:
    """Drive 每日结算: raise 哥布林遗迹 + 圣石洞穴 to MAX, optionally run it.

    `observe()` must return:
        page        : front | settlement | dialog | unknown
        client_size : [w, h]
        rows        : parse_rows output (settlement page)
        buttons     : parse_buttons output
        counts      : parse_counts output
        dialog      : {"rows": ..., "counts": ..., "title": bool, "hard": bool}
        front_icon  : [x, y] normalized click point for the 每日结算 icon
        onekey      : [x, y] normalized click point for 一键进行
    `act(action)` performs the input and returns {"performed": bool}.
    """

    def __init__(self, observe, act, *, attribute=None, run: bool = False,
                 clock=time.monotonic, pause=time.sleep, timeout: float = 180.0):
        self.observe = observe
        self.act = act
        self.want = normalize_attribute(attribute)
        self.run_flag = bool(run)
        self.clock = clock
        self.pause = pause
        self.timeout = min(max(float(timeout), 40.0), 360.0)

    # -- reporting ---------------------------------------------------------
    def run(self) -> dict:
        started = self.clock()
        deadline = started + self.timeout
        steps: list[str] = []
        attempts: dict[str, int] = {}
        report: dict = {
            "goblin": {"difficulty": None, "count": None, "maxed": False,
                       "skipped": None},
            "stone": {"attribute": None, "count": None, "maxed": False},
            "run_started": False,
        }
        stage = "initial"
        grace = started + 22.0
        settle = 0.0
        last: dict = {}
        hud: list = []
        dialog_rows: dict = {}
        pins = {"goblin": {"tries": 0, "seen": None},
                "stone": {"tries": 0, "seen": None}}
        drags = 0
        onekey_done = False
        post_run = 0
        decided = False

        def out(ok: bool, reason: str) -> dict:
            return {
                "ok": ok,
                "reason": reason,
                "stage": stage,
                "steps": steps,
                "attempts": attempts,
                "elapsed": round(self.clock() - started, 2),
                "requested": self.want,
                "run_requested": self.run_flag,
                "hud": hud,
                "dialog_rows": sorted(dialog_rows),
                **report,
                "state": last,
            }

        def bump(tag: str) -> int:
            attempts[tag] = attempts.get(tag, 0) + 1
            return attempts[tag]

        def quota(tag: str) -> bool:
            return attempts.get(tag, 0) < LIMITS.get(tag, 1)

        try:
            for _ in range(300):
                now = self.clock()
                if now >= deadline:
                    return out(False, "timeout")
                if now < settle:
                    self.pause(min(0.25, max(0.0, settle - now)))
                    continue

                obs = self.observe()
                page = obs.get("page", "unknown")
                stage = page
                last = {"page": page, "client_size": obs.get("client_size")}
                rows = obs.get("rows") or {}
                if onekey_done and page != "settlement":
                    # 一键进行 was pressed and the page has moved on: the run
                    # is under way, report instead of chasing the result screen.
                    return out(True, "run_started")
                report["goblin"]["difficulty"] = (
                    (rows.get(GOBLIN) or {}).get("diff_text"))
                report["stone"]["attribute"] = (
                    (rows.get(STONE) or {}).get("attr"))

                if page == "front":
                    if not quota("open_settlement"):
                        return out(False, "front_did_not_advance")
                    point = obs.get("front_icon")
                    if not point:
                        return out(False, "settlement_icon_not_found")
                    bump("open_settlement")
                    steps.append("open_settlement")
                    self.act({"kind": "click", "x": point[0], "y": point[1]})
                    grace = min(deadline, self.clock() + BUDGETS["open_settlement"])
                    settle = min(deadline, self.clock() + 1.2)
                    continue

                if page == "dialog":
                    info = obs.get("dialog") or {}
                    dialog_rows = info.get("rows") or {}
                    hud = info.get("counts") or []
                    if not info.get("title"):
                        if self.clock() >= grace:
                            return out(False, "dialog_not_recognized")
                        settle = min(deadline, self.clock() + 0.6)
                        continue

                    if not decided:
                        if self.want is None:
                            least = least_attribute(hud)
                            if least is None:
                                return out(False, "hud_counts_unreadable")
                            self.want = least
                            steps.append(f"least={least}")
                        decided = True
                        report["stone"]["attribute"] = self.want

                    cave = CAVE_OF_ATTR[self.want]
                    if cave not in dialog_rows:
                        if not quota("scroll_list") or drags >= 3:
                            return out(False, f"cave_not_listed:{cave}")
                        bump("scroll_list")
                        drags += 1
                        steps.append("scroll_list")
                        self.act({"kind": "drag",
                                  "x1": 0.45, "y1": 0.62,
                                  "x2": 0.45, "y2": 0.42,
                                  "duration": 0.6})
                        settle = min(deadline, self.clock() + 1.2)
                        continue

                    row = dialog_rows[cave]
                    if not info.get("hard"):
                        if attempts.get("pick_hard", 0) >= 2:
                            return out(False, "hard_not_selected")
                        bump("pick_hard")
                        steps.append("pick_hard")
                        point = info.get("hard_point") or [0.6439, 0.3106]
                        self.act({"kind": "click", "x": point[0], "y": point[1]})
                        settle = min(deadline, self.clock() + 0.9)
                        continue
                    if info.get("selected") != self.want:
                        if attempts.get("pick_cave", 0) >= 3:
                            return out(False, f"cave_not_selected:{cave}")
                        bump("pick_cave")
                        steps.append(f"pick_cave:{cave}")
                        self.act({"kind": "click", "x": row["x"], "y": row["y"]})
                        settle = min(deadline, self.clock() + 0.9)
                        continue
                    if not quota("confirm_dialog"):
                        return out(False, "dialog_did_not_close")
                    bump("confirm_dialog")
                    steps.append("confirm_dialog")
                    self.act({"kind": "click",
                              "x": info.get("ok_point", [0.5586, 0.7537])[0],
                              "y": info.get("ok_point", [0.5586, 0.7537])[1]})
                    grace = min(deadline, self.clock() + BUDGETS["confirm_dialog"])
                    settle = min(deadline, self.clock() + 1.2)
                    continue

                if page != "settlement":
                    if self.clock() >= grace:
                        return out(False, "unrecognized_page")
                    self.pause(min(0.3, max(0.0, deadline - self.clock())))
                    continue

                buttons = obs.get("buttons") or []
                counts = obs.get("counts") or []
                goblin = rows.get(GOBLIN)
                stone = rows.get(STONE)
                if not goblin or not stone:
                    if self.clock() >= grace:
                        return out(False, "settlement_rows_not_found")
                    settle = min(deadline, self.clock() + 0.8)
                    continue

                gob_count = nearest_count(counts, goblin["title_y"])
                if gob_count:
                    report["goblin"]["count"] = gob_count["count"]
                stone_count = nearest_count(counts, stone["title_y"])
                if stone_count:
                    report["stone"]["count"] = stone_count["count"]

                # 1) 哥布林遗迹 -> MAX (only when the difficulty really is 极难).
                if not report["goblin"]["maxed"]:
                    if goblin.get("level") != HARD:
                        report["goblin"]["skipped"] = (
                            f"difficulty={goblin.get('diff_text')}")
                        report["goblin"]["maxed"] = True
                        steps.append("goblin_skipped")
                        settle = min(deadline, self.clock() + 0.4)
                        continue
                    verdict = pin_state(pins["goblin"], gob_count)
                    if verdict == "unstable":
                        return out(False, "goblin_max_unstable")
                    if verdict == "maxed":
                        report["goblin"]["maxed"] = True
                        steps.append(f"goblin_maxed={report['goblin']['count']}")
                        settle = min(deadline, self.clock() + 0.4)
                        continue
                    button = nearest_button(buttons, goblin["diff_y"])
                    if not button:
                        return out(False, "goblin_max_not_found")
                    steps.append(f"goblin_max#{pins['goblin']['tries']}")
                    self.act({"kind": "click", "x": button["x"], "y": button["y"]})
                    grace = min(deadline, self.clock() + BUDGETS["click_max"])
                    settle = min(deadline, self.clock() + 0.8)
                    continue

                # 2) 圣石洞穴 -> open the modal unless it already shows the cave.
                if self.want is None or stone.get("attr") != self.want:
                    if not quota("open_dialog"):
                        return out(False, "stone_row_did_not_open")
                    bump("open_dialog")
                    steps.append("open_dialog")
                    self.act({"kind": "click",
                              "x": stone.get("diff_x") or 0.170,
                              "y": stone["diff_y"]})
                    grace = min(deadline, self.clock() + BUDGETS["open_dialog"])
                    settle = min(deadline, self.clock() + 1.2)
                    continue

                # 3) 圣石洞穴 -> MAX.
                if not report["stone"]["maxed"]:
                    verdict = pin_state(pins["stone"], stone_count)
                    if verdict == "unstable":
                        return out(False, "stone_max_unstable")
                    if verdict == "maxed":
                        report["stone"]["maxed"] = True
                        steps.append(f"stone_maxed={report['stone']['count']}")
                        settle = min(deadline, self.clock() + 0.4)
                        continue
                    button = nearest_button(buttons, stone["diff_y"])
                    if not button:
                        return out(False, "stone_max_not_found")
                    steps.append(f"stone_max#{pins['stone']['tries']}")
                    self.act({"kind": "click", "x": button["x"], "y": button["y"]})
                    grace = min(deadline, self.clock() + BUDGETS["click_max"])
                    settle = min(deadline, self.clock() + 0.8)
                    continue

                # 4) 一键进行 - only on an explicit request, exactly once.
                if not self.run_flag:
                    return out(True, "ready_to_run")
                if onekey_done:
                    # The page still looks unchanged a few frames after the
                    # click (the reward overlay covers it), so stop here rather
                    # than wait out the whole settle budget.
                    if post_run >= 4:
                        return out(True, "run_clicked")
                    post_run += 1
                    settle = min(deadline, self.clock() + 0.8)
                    continue
                point = obs.get("onekey")
                if not point:
                    return out(False, "onekey_not_found")
                onekey_done = True
                report["run_started"] = True
                bump("start_run")
                steps.append("onekey")
                self.act({"kind": "click", "x": point[0], "y": point[1]})
                settle = min(deadline, self.clock() + BUDGETS["start_run"])
                continue
            return out(False, "step_limit")
        except Exception as exc:
            failed = out(False, "settlement_failed")
            failed["message"] = str(exc)
            return failed
