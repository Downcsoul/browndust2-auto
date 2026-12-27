"""Bounded automation for the daily refine run (taught 2026-12-06).

Pure decision logic. The MCP layer supplies a *driver* (observation, clicks,
drags, star-badge pixel test) so this module runs offline with a fake driver
and no game window.

SC's rules for the run:

  1. One equipment per day, picked at random from the ones carrying the
     custom marker (the white star at the icon's left edge). A single refine
     run is enough; nothing else is refined.
  2. 反复次数 is clicked once in the middle of its slider: any value inside
     2000-3000 is accepted.
  3. 设置目标分数 is pushed to its maximum (24) with the + button.
  4. Press 精炼 once, confirm the result, then go back to the front page.
     Reaching the target score is NOT required — the action itself is the
     daily task.

Page chain:

    front -> 背包 -> 头盔(装备页) -> 排序(星形按钮 -> 拖到底 -> 按自定义标记排序)
          -> 随机挑一个带星格 -> 详情面板 -> 精炼 -> 精炼页
          -> 连续精炼 -> 设置弹窗(反复次数, 目标分数) -> 精炼
          -> 精炼结果 -> 确认 -> back x2 -> front

The refine is one-shot: once 精炼 has been pressed no branch is retried.
"""
from __future__ import annotations

import random
import time

# 反复次数: SC 只要求落在 2000-3000 这一段，具体值不重要。
REPEAT_MIN = 2000
REPEAT_MAX = 3000
REPEAT_FLOOR = 1
REPEAT_CEIL = 5000

# 目标分数上限，游戏里点 + 最多到 24。
TARGET_MAX = 24

# 客户端归一化坐标，2026-12-06 在 2560x1440 客户区实测。
POINTS = {
    "bag": (0.1926, 0.9458),
    "helmet": (0.0852, 0.2236),
    "sort": (0.9293, 0.0896),
    "back": (0.0262, 0.0465),
    "detail_back": (0.0938, 0.0305),
    "detail_refine": (0.7098, 0.7168),
    "cont_refine": (0.6769, 0.9313),
    "repeat_mid": (0.5019, 0.4556),
    "target_plus": (0.6738, 0.6491),
    "dialog_refine": (0.5418, 0.7708),
    "dialog_cancel": (0.4195, 0.7715),
    "result_confirm": (0.5000, 0.7104),
}

# 页面判据。弹窗是覆盖层，必须排在它所覆盖的页面之前。
RESULT_MARKERS = ("精炼结果", "精炼次数")
SETTINGS_MARKERS = ("反复次数", "设置目标分数")
REFINE_MARKERS = ("精炼装备分数",)
DETAIL_MARKERS = ("设置自定义标记", "穿戴")
SORT_MARKERS = ("排序",)
EQUIPMENT_MARKERS = ("比较", "一键强化")
BAG_MARKERS = ("道具分类", "消耗品")
FRONT_MARKERS = ("我的小屋", "好友", "公会")

BUDGETS = {
    "open_bag": 12.0,
    "open_equipment": 12.0,
    "sort_menu": 10.0,
    "apply_sort": 12.0,
    "pick_cell": 18.0,
    "open_refine": 15.0,
    "open_settings": 12.0,
    "repeat": 10.0,
    "target": 10.0,
    "refine": 180.0,
    "confirm": 15.0,
    "back": 12.0,
}

# 最多拖几次排序滑块。列表里带「排序」的项比一屏多，第一屏看不到自定义标记。
MAX_SLIDER_DRAGS = 4


def norm(text) -> str:
    return "".join(str(text).lower().split())


def _hit(texts, markers) -> bool:
    """Conservative box-level match; a marker buried in a long line is not a label."""
    for raw in texts:
        item = norm(raw)
        if not item:
            continue
        for marker in markers:
            key = norm(marker)
            if key in item and len(item) <= len(key) + 4:
                return True
    return False


def classify(texts) -> str:
    """Identify the current page from one frame's OCR boxes."""
    items = [str(text) for text in texts]
    if _hit(items, RESULT_MARKERS):
        return "result"
    if _hit(items, SETTINGS_MARKERS):
        return "settings"
    if _hit(items, REFINE_MARKERS):
        return "refine"
    if _hit(items, DETAIL_MARKERS):
        return "detail"
    if _hit(items, SORT_MARKERS):
        return "sort"
    if _hit(items, EQUIPMENT_MARKERS):
        return "equipment"
    if _hit(items, BAG_MARKERS):
        return "bag"
    if _hit(items, FRONT_MARKERS):
        return "front"
    return "unknown"


def parse_value(text):
    """'2,533次' -> 2533, '24分' -> 24. Returns None when there is no digit."""
    digits = "".join(ch for ch in str(text) if ch.isdigit() or ch == ",")
    digits = digits.replace(",", "")
    if not digits:
        return None
    try:
        return int(digits)
    except ValueError:
        return None


def repeat_ok(value) -> bool:
    return value is not None and REPEAT_MIN <= int(value) <= REPEAT_MAX


def repeat_shift(value) -> float:
    """滑块相对中点的横向偏移量：低于区间往右推，高于往左推。"""
    if value is None:
        return 0.0
    if int(value) < REPEAT_MIN:
        gap = (REPEAT_MIN - int(value)) / max(1, REPEAT_CEIL - REPEAT_FLOOR)
        return min(0.12, 0.015 + gap * 0.6)
    gap = (int(value) - REPEAT_MAX) / max(1, REPEAT_CEIL - REPEAT_FLOOR)
    return -min(0.12, 0.015 + gap * 0.6)


class RefineDailyFlow:
    """Linear checkpoint runner: one ordered pass, bounded retries per step."""

    def __init__(self, driver, *, clock=time.monotonic, pause=time.sleep,
                 timeout: float = 420.0, stop_before_refine: bool = False,
                 rng: random.Random | None = None):
        self.driver = driver
        self.clock = clock
        self.pause = pause
        self.timeout = min(max(float(timeout), 90.0), 900.0)
        self.stop_before_refine = bool(stop_before_refine)
        self.rng = rng or random.Random()
        self.steps: list[str] = []
        self.attempts: dict[str, int] = {}
        self.cell: tuple[int, int] | None = None
        self.starred: list[tuple[int, int]] = []
        self.repeat_value: int | None = None
        self.target_value: int | None = None
        self.refine_pressed = False

    # -- primitives ---------------------------------------------------------
    def _observe(self) -> dict:
        return self.driver.observe()

    def _click(self, name: str) -> None:
        self.attempts[name] = self.attempts.get(name, 0) + 1
        self.driver.click(name)
        self.steps.append(name)

    def _click_point(self, name: str, nx: float, ny: float) -> None:
        self.attempts[name] = self.attempts.get(name, 0) + 1
        self.driver.click_point(nx, ny)
        self.steps.append(name)

    def _wait_page(self, want: str, *, tries: int = 8, budget: float = 12.0,
                   pause_seconds: float | None = None) -> dict | None:
        """Poll until the page matches, returning the observation that did."""
        end = self.clock() + budget
        latest = None
        step = self.driver.settle_seconds if pause_seconds is None else pause_seconds
        for _ in range(max(1, tries)):
            latest = self._observe()
            if latest.get("page") == want:
                return latest
            if self.clock() >= end:
                break
            self.pause(step)
        return None

    # -- steps --------------------------------------------------------------
    def _ensure_front(self) -> bool:
        """Leave any page by its back arrow until the front page is confirmed."""
        blanks = 0
        for _ in range(8):
            page = self._observe().get("page")
            if page == "front":
                return True
            if page == "unknown":
                # 过场/淡入帧不是新页面，等一帧再看，不盲点返回。
                blanks += 1
                if blanks >= 3:
                    return False
                self.pause(self.driver.settle_seconds)
                continue
            blanks = 0
            if page == "result":
                self._click("result_confirm")
            elif page == "settings":
                self._click("dialog_cancel")
            elif page == "detail":
                self._click("detail_back")
            else:
                self._click("back")
            self.pause(self.driver.settle_seconds)
        return False

    def _apply_custom_sort(self) -> bool:
        """星形按钮 -> 拖出「自定义标记」-> 点成「有自定义标记优先」-> 点空白收起。

        2026-12-06 实测：菜单一屏只放 4 项，自定义标记在最下面，得把列表
        内容往上拖才露出来；点过之后菜单不会自己关；再点一次星形按钮会
        **撤销**刚选的排序，ESC 完全没反应，只有点菜单外的空白处才是
        「保留当前排序并收起」。
        """
        self._click("sort")
        if self._wait_page("sort", budget=BUDGETS["sort_menu"]) is None:
            return False
        applied = False
        for _ in range(MAX_SLIDER_DRAGS + 1):
            obs = self._observe()
            items = obs.get("sort_items") or []
            target = next(
                (it for it in items if "自定义标记" in str(it.get("text", ""))), None
            )
            if target is None:
                self.driver.drag_slider()
                self.steps.append("drag_slider")
                self.pause(self.driver.settle_seconds)
                continue
            if "有" in str(target.get("text", "")):
                applied = True
                break
            self._click_point("sort_custom", float(target["x"]), float(target["y"]))
            self.pause(self.driver.settle_seconds)
            again = next(
                (it for it in (self._observe().get("sort_items") or [])
                 if "自定义标记" in str(it.get("text", ""))), None
            )
            if again is not None and "有" in str(again.get("text", "")):
                applied = True
                break
            # 没变成「有」：多半是被当成取消，再点一轮（最多两轮）

        self.driver.close_sort_menu()
        self.pause(self.driver.settle_seconds)
        # 排序是否真的生效交给下一步的星标检测说话：认不到星就中止，绝不盲点。
        return applied

    def _pick_starred_cell(self) -> tuple[int, int] | None:
        """挑一个带星的格子；一次都没认出来就放弃，绝不盲点。"""
        for attempt in range(4):
            obs = self._observe()
            if obs.get("page") not in ("equipment", "sort"):
                return None
            starred = list(obs.get("starred") or [])
            if starred:
                self.starred = starred
                return self.rng.choice(starred)
            self.pause(self.driver.settle_seconds if attempt < 2 else 1.5)
        return None

    def _set_repeat(self) -> bool:
        self._click("repeat_mid")
        self.pause(self.driver.settle_seconds)
        for attempt in range(4):
            value = parse_value(self.driver.repeat())
            if value is None:
                return False
            if repeat_ok(value):
                self.repeat_value = value
                return True
            x, y = POINTS["repeat_mid"]
            shift = repeat_shift(value)
            if shift == 0:
                return False
            self.driver.click_point(x + shift, y)
            self.steps.append(f"repeat_nudge{shift:+.3f}")
            self.pause(self.driver.settle_seconds)
        value = parse_value(self.driver.repeat())
        if repeat_ok(value):
            self.repeat_value = value
            return True
        return False

    def _set_target(self) -> bool:
        for _ in range(TARGET_MAX + 4):
            value = parse_value(self.driver.target())
            if value is None:
                return False
            if value >= TARGET_MAX:
                self.target_value = value
                return True
            self._click("target_plus")
            self.pause(self.driver.settle_seconds)
        value = parse_value(self.driver.target())
        if value is not None and value >= TARGET_MAX:
            self.target_value = value
            return True
        return False

    # -- run ----------------------------------------------------------------
    def run(self) -> dict:
        started = self.clock()
        stage = "start"
        try:
            if not self._ensure_front():
                return self._out(False, "front_not_confirmed", stage)

            stage = "open_bag"
            self._click("bag")
            if self._wait_page("bag", budget=BUDGETS["open_bag"]) is None:
                return self._out(False, "bag_not_confirmed", stage)

            stage = "open_equipment"
            self._click("helmet")
            if self._wait_page("equipment", budget=BUDGETS["open_equipment"]) is None:
                return self._out(False, "equipment_not_confirmed", stage)

            stage = "sort"
            if not self._apply_custom_sort():
                return self._out(False, "custom_sort_not_applied", stage)
            self.pause(self.driver.settle_seconds)

            stage = "pick_cell"
            cell = self._pick_starred_cell()
            if cell is None:
                return self._out(False, "no_starred_item", stage)
            self.cell = cell
            self.driver.click_cell(cell[0], cell[1])
            self.steps.append(f"cell({cell[0]},{cell[1]})")
            if self._wait_page("detail", budget=BUDGETS["pick_cell"]) is None:
                if self._observe().get("page") == "equipment":
                    self.driver.click_cell(cell[0], cell[1])
                    self.steps.append(f"cell({cell[0]},{cell[1]})")
                    if self._wait_page("detail", budget=BUDGETS["pick_cell"]) is None:
                        return self._out(False, "detail_not_confirmed", stage)
                else:
                    return self._out(False, "detail_not_confirmed", stage)

            stage = "open_refine"
            self.pause(self.driver.settle_seconds)
            self._click("detail_refine")
            if self._wait_page("refine", budget=BUDGETS["open_refine"]) is None:
                if self._observe().get("page") == "detail":
                    self._click("detail_refine")
                    if self._wait_page("refine", budget=BUDGETS["open_refine"]) is None:
                        return self._out(False, "refine_page_not_confirmed", stage)
                else:
                    return self._out(False, "refine_page_not_confirmed", stage)

            stage = "open_settings"
            # 页面刚切过来就点会被吞掉（实测过一次直接弹回前台），先停一拍。
            self.pause(max(0.8, self.driver.settle_seconds))
            self._click("cont_refine")
            if self._wait_page("settings", budget=BUDGETS["open_settings"]) is None:
                if self._observe().get("page") == "refine":
                    self._click("cont_refine")
                    if self._wait_page("settings", budget=BUDGETS["open_settings"]) is None:
                        return self._out(False, "settings_not_confirmed", stage)
                else:
                    return self._out(False, "settings_not_confirmed", stage)

            stage = "repeat"
            if not self._set_repeat():
                self._click("dialog_cancel")
                return self._out(False, "repeat_out_of_range", stage)

            stage = "target"
            if not self._set_target():
                self._click("dialog_cancel")
                return self._out(False, "target_not_maxed", stage)

            if self.stop_before_refine:
                return self._out(True, "settings_ready", "stop_before_refine")

            stage = "refine"
            if self.clock() >= started + self.timeout:
                return self._out(False, "timeout", stage)
            # 唯一花钱的一步：点之前把整页重读一遍，页面对不上或数值不对就不点。
            check = self._observe()
            if (check.get("page") != "settings"
                    or not repeat_ok(parse_value(self.driver.repeat()))
                    or (parse_value(self.driver.target()) or 0) < TARGET_MAX):
                self._click("dialog_cancel")
                return self._out(False, "settings_changed", stage)
            self._click("dialog_refine")
            self.refine_pressed = True
            if self._wait_page("result", tries=40, budget=BUDGETS["refine"],
                               pause_seconds=getattr(self.driver, "result_pause", 3.0)) is None:
                return self._out(False, "result_not_shown", stage)

            stage = "confirm"
            self._click("result_confirm")
            if self._wait_page("refine", budget=BUDGETS["confirm"]) is None:
                # 有的情况下确认后直接回到装备页
                if self._observe().get("page") != "equipment":
                    return self._out(False, "refine_not_restored", stage)

            stage = "back_to_front"
            if not self._ensure_front():
                return self._out(False, "front_not_restored", stage)

            return self._out(True, "refine_daily_complete", stage)
        except Exception as exc:  # noqa: BLE001 - surfaced to the caller
            failed = self._out(False, "refine_daily_failed", stage)
            failed["message"] = str(exc)
            return failed

    def _out(self, ok: bool, reason: str, stage: str) -> dict:
        return {
            "ok": ok,
            "reason": reason,
            "stage": stage,
            "cell": list(self.cell) if self.cell else None,
            "repeat": self.repeat_value,
            "target": self.target_value,
            "refine_pressed": self.refine_pressed,
            "steps": list(self.steps),
            "attempts": dict(self.attempts),
        }
