"""Bounded automation for the daily equipment craft run (taught 2026-12-01).

Pure decision logic. The MCP layer supplies a *driver* (observation, clicks,
drags) so this module runs offline with a fake driver and no game window.

SC's rules for the run:

  1. One weapon per day, sword first. Take the sword only when its MAX
     quantity reaches a full batch (2000); otherwise go back to the list and
     take the staff.
  2. 单个目标强化值 is always 7 and 金额上限 stays at 1,000,000. The value is
     NOT remembered by the game across sessions, so it is re-read and
     corrected on every run.
  3. 自动分解 must be ON. The game does not remember the toggle either.
  4. Finish on the front page.

Page chain:

    front -> 背包 -> 头盔 -> 装备 -> 装备制作 -> list
          -> [scroll to bottom] -> N row cell 1 (铁剑) / cell 2 (法杖)
          -> detail -> MAX -> 强化设置 -> (强化值=7, 自动分解=on)
          -> 强化 -> 强化结果 -> 确认 -> back x3 -> front

Everything spends real materials, so the whole run is one-shot: no step is
retried once the 强化 button has been pressed.
"""
from __future__ import annotations

import time

# A full batch. The MAX slider is capped at 2000 by the game itself, so this
# doubles as "did the sword have enough materials to be worth doing".
FULL_BATCH = 2000
TARGET_ENHANCE = 7
ENHANCE_MIN, ENHANCE_MAX = 1, 10
AMOUNT_CAP = 1_000_000

# Normalised control points, measured on a live 2560x1476 client on
# 2026-12-01. The N-row cells are only valid once the list is scrolled all the
# way to the bottom (see _scroll_to_bottom).
POINTS = {
    "bag": (0.1930, 0.9465),
    "helmet": (0.0852, 0.2236),
    "craft_entry": (0.6629, 0.9309),
    "back_equipment": (0.0605, 0.0285),
    "back_list": (0.0605, 0.0271),
    "back_detail": (0.0938, 0.0305),
    "n_cell_sword": (0.4059, 0.7961),
    "n_cell_staff": (0.4715, 0.7961),
    "max": (0.3758, 0.8394),
    "settings": (0.5883, 0.9377),
    "enh_minus": (0.4238, 0.3319),
    "enh_plus": (0.6777, 0.3319),
    "toggle": (0.6641, 0.6491),
    "cancel": (0.4559, 0.7615),
    "enhance": (0.5441, 0.7615),
    "confirm": (0.5000, 0.7351),
}

WEAPONS = {
    "sword": {"cell": "n_cell_sword", "name": "佣兵剑", "label": "铁剑"},
    "staff": {"cell": "n_cell_staff", "name": "佣兵手杖", "label": "法杖"},
}

# Page identity. Order matters. 「装备制作」和「查看详情」两个词在装备页与制作
# 列表页都会出现，所以装备页只用「一键强化 / 一键分解」这一对独有按钮认；
# 弹窗是覆盖层，必须排在它们所覆盖的页面之前。
RESULT_MARKERS = ("强化结果", "总消耗费用", "分解结果")
SETTINGS_MARKERS = ("单个目标强化值", "自动分解", "强化尝试次数", "金额上限",
                    "装备制作数量")
EQUIPMENT_MARKERS = ("一键强化", "一键分解")
# 装备页也有「装备制作」四个字，所以详情页不能用一个裸的「制作」当判据。
DETAIL_MARKERS = ("所需材料", "强化设置", "查看概率")
LIST_MARKERS = ("查看详情",)
BAG_MARKERS = ("道具分类", "一键使用箱子", "消耗品")
FRONT_MARKERS = ("我的小屋", "经营管理", "街机游戏", "抽抽乐", "珍藏集")

# The 自动分解 row swaps two whole rows when it is switched on, which is a much
# more reliable state cue than the toggle colour.
AUTODISMANTLE_OFF_MARKERS = ("金额上限", "强化尝试次数")
AUTODISMANTLE_ON_MARKERS = ("装备制作数量",)

BUDGETS = {
    "open_bag": 12.0,
    "open_equipment": 12.0,
    "open_list": 18.0,
    "pick_cell": 18.0,
    "max": 8.0,
    "settings": 12.0,
    "enhance": 30.0,
    "confirm": 12.0,
    "back": 12.0,
}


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
            if key in item and len(item) <= len(key) + 3:
                return True
    return False


def classify(texts) -> str:
    """Identify the current page from one frame's OCR boxes."""
    items = [str(text) for text in texts]
    if _hit(items, RESULT_MARKERS):
        return "result"
    if _hit(items, SETTINGS_MARKERS):
        return "settings"
    if _hit(items, EQUIPMENT_MARKERS):
        return "equipment"
    if _hit(items, DETAIL_MARKERS):
        return "detail"
    if _hit(items, LIST_MARKERS):
        return "list"
    if _hit(items, BAG_MARKERS):
        return "bag"
    if _hit(items, FRONT_MARKERS):
        return "front"
    return "unknown"


def parse_count(text):
    """'465个' / '2,000个' -> int. Returns None when no digit group is present."""
    digits = "".join(ch for ch in str(text) if ch.isdigit() or ch == ",")
    digits = digits.replace(",", "")
    if not digits:
        return None
    try:
        return int(digits)
    except ValueError:
        return None


def parse_money(text):
    """'580K' -> 580000, '1,000,000' -> 1000000, '290' -> 290."""
    raw = str(text).strip().replace(",", "").replace("，", "")
    if not raw:
        return None
    scale = 1
    if raw[-1] in "kK":
        scale, raw = 1000, raw[:-1]
    elif raw[-1] in "mM":
        scale, raw = 1_000_000, raw[:-1]
    try:
        return int(float(raw) * scale)
    except ValueError:
        return None


def want_staff(sword_qty) -> bool:
    """Sword first: switch only when the sword cannot reach a full batch."""
    return sword_qty is None or int(sword_qty) < FULL_BATCH


def enhance_adjust(current, target: int = TARGET_ENHANCE) -> list[str]:
    """Clicks needed on the 单个目标强化值 +/- pair to reach the target."""
    if current is None:
        raise ValueError("enhance value unknown")
    current = int(current)
    delta = int(target) - current
    if delta == 0:
        return []
    return ["enh_plus"] * delta if delta > 0 else ["enh_minus"] * (-delta)


def settings_state(texts):
    """(enhance_on, amount) read from the 强化设置 dialog."""
    items = [str(text) for text in texts]
    if _hit(items, AUTODISMANTLE_ON_MARKERS):
        enhance_on = True
    elif _hit(items, AUTODISMANTLE_OFF_MARKERS):
        enhance_on = False
    else:
        enhance_on = None
    amount = next((parse_money(text) for text in items
                   if text.strip()[-1:] in ("K", "k", "M", "m")
                   or "," in text and text.replace(",", "").isdigit()), None)
    return enhance_on, amount


class CraftDailyFlow:
    """Linear checkpoint runner: one ordered pass, bounded retries per step."""

    def __init__(self, driver, *, clock=time.monotonic, pause=time.sleep,
                 timeout: float = 240.0, stop_before_enhance: bool = False):
        self.driver = driver
        self.clock = clock
        self.pause = pause
        self.timeout = min(max(float(timeout), 60.0), 600.0)
        self.stop_before_enhance = bool(stop_before_enhance)
        self.steps: list[str] = []
        self.attempts: dict[str, int] = {}
        self.weapon: str | None = None
        self.quantity: int | None = None
        self.enhance_value: int | None = None
        self.amount: int | None = None
        self.enhance_pressed = False

    # -- primitives ---------------------------------------------------------
    def _observe(self) -> dict:
        return self.driver.observe()

    def _click(self, name: str) -> dict:
        self.attempts[name] = self.attempts.get(name, 0) + 1
        self.driver.click(name)
        self.steps.append(name)
        return {}

    def _wait_page(self, want: str, *, tries: int = 4,
                   budget: float = 12.0) -> dict | None:
        """Poll until the page matches, returning the observation that did."""
        end = self.clock() + budget
        latest = None
        for _ in range(max(1, tries)):
            latest = self._observe()
            if latest.get("page") == want:
                return latest
            if self.clock() >= end:
                break
            self.pause(self.driver.settle_seconds)
        return None

    # -- steps --------------------------------------------------------------
    def _ensure_front(self) -> bool:
        """Leave any page by its back arrow until the front page is confirmed."""
        for _ in range(5):
            obs = self._observe()
            page = obs.get("page")
            if page == "front":
                return True
            point = {
                "detail": "back_detail",
                "list": "back_list",
                "equipment": "back_equipment",
                "bag": "back_equipment",
                "settings": "cancel",
            }.get(page)
            if page == "settings":
                self._click("cancel")
            elif point:
                self._click(point)
            else:
                return False
            self.pause(self.driver.settle_seconds)
        return False

    def _scroll_to_bottom(self) -> bool:
        """Drive the grid to its end with a fixed overshoot.

        The list clamps at the bottom, so five long drags always land on the
        same layout. Pixel-diffing instead would never settle: the page keeps
        its idle animation running. The N-row cells below are only correct in
        this clamped state, and a wrong cell is caught by the title check in
        _open_detail before anything is spent.
        """
        for _ in range(5):
            if self._observe().get("page") != "list":
                return False
            self.driver.drag_up()
            self.steps.append("drag_up")
            self.pause(self.driver.settle_seconds)
        return self._observe().get("page") == "list"

    def _open_detail(self, weapon: str) -> dict | None:
        cell = WEAPONS[weapon]["cell"]
        self._click(cell)
        obs = self._wait_page("detail", budget=BUDGETS["pick_cell"])
        if obs is None:
            return None
        # The detail page header must name the weapon we meant to pick. A
        # wrong cell is a hard stop: crafting the wrong item spends materials.
        title = str(obs.get("title") or "")
        if WEAPONS[weapon]["name"] not in title:
            return None
        return obs

    def _read_max_quantity(self) -> int | None:
        self._click("max")
        self.pause(self.driver.settle_seconds)
        obs = self._observe()
        return obs.get("quantity")

    def _set_enhance_value(self) -> bool:
        # 每一次都用小 ROI 单读数，整页 OCR 太贵，循环十几次会拖垮等待预算。
        for _ in range(ENHANCE_MAX + 3):
            current = self.driver.enhance_value()
            if current == TARGET_ENHANCE:
                self.enhance_value = current
                return True
            try:
                clicks = enhance_adjust(current, TARGET_ENHANCE)
            except ValueError:
                return False
            if not clicks:
                return True
            self._click(clicks[0])
            self.pause(self.driver.settle_seconds)
        return False

    def _ensure_autodismantle(self) -> bool:
        # 开关状态读不出来时绝不盲点，否则可能把已经打开的关掉。
        for _ in range(4):
            state = self.driver.autodismantle()
            if state is True:
                return True
            if state is False:
                self._click("toggle")
                self.pause(self.driver.settle_seconds)
                continue
            self.pause(self.driver.settle_seconds)
        return self.driver.autodismantle() is True

    # -- run ----------------------------------------------------------------
    def run(self) -> dict:
        started = self.clock()
        deadline = started + self.timeout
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

            stage = "open_list"
            self._click("craft_entry")
            if self._wait_page("list", budget=BUDGETS["open_list"]) is None:
                return self._out(False, "list_not_confirmed", stage)

            stage = "scroll"
            if not self._scroll_to_bottom():
                return self._out(False, "list_not_scrolled", stage)

            stage = "sword"
            detail = self._open_detail("sword")
            if detail is None:
                return self._out(False, "sword_not_opened", stage)
            self.weapon = "sword"
            self.quantity = self._read_max_quantity()
            stage = "sword_quantity"

            if self.quantity is None:
                return self._out(False, "quantity_unreadable", stage)

            if want_staff(self.quantity):
                # Not enough sword material for a full batch: go back to the
                # list and take the staff instead.
                self._click("back_detail")
                if self._wait_page("list", budget=BUDGETS["back"]) is None:
                    return self._out(False, "list_not_confirmed", "back_to_list")
                stage = "staff"
                detail = self._open_detail("staff")
                if detail is None:
                    return self._out(False, "staff_not_opened", stage)
                self.weapon = "staff"
                self.quantity = self._read_max_quantity()
                if self.quantity is None:
                    return self._out(False, "quantity_unreadable", stage)

            stage = "settings"
            self._click("settings")
            if self._wait_page("settings", budget=BUDGETS["settings"]) is None:
                return self._out(False, "settings_not_confirmed", stage)

            stage = "enhance_value"
            if not self._set_enhance_value():
                return self._out(False, "enhance_value_unset", stage)

            stage = "autodismantle"
            if not self._ensure_autodismantle():
                return self._out(False, "autodismantle_not_on", stage)

            obs = self._observe()
            self.amount = self.driver.amount()
            if self.amount is not None and self.amount > AMOUNT_CAP:
                self._click("cancel")
                return self._out(False, "amount_over_cap", stage)

            if self.stop_before_enhance:
                stage = "stop_before_enhance"
                return self._out(True, "settings_ready", stage)

            stage = "enhance"
            if self.clock() >= deadline:
                return self._out(False, "timeout", stage)
            self._click("enhance")
            self.enhance_pressed = True
            if self._wait_page("result", budget=BUDGETS["enhance"]) is None:
                return self._out(False, "result_not_shown", stage)

            stage = "confirm"
            self._click("confirm")
            if self._wait_page("detail", budget=BUDGETS["confirm"]) is None:
                return self._out(False, "detail_not_restored", stage)

            stage = "back_to_front"
            if not self._ensure_front():
                return self._out(False, "front_not_restored", stage)

            return self._out(True, "equip_craft_complete", stage)
        except Exception as exc:  # noqa: BLE001 - surfaced to the caller
            failed = self._out(False, "equip_craft_failed", stage)
            failed["message"] = str(exc)
            return failed

    def _out(self, ok: bool, reason: str, stage: str) -> dict:
        return {
            "ok": ok,
            "reason": reason,
            "stage": stage,
            "weapon": self.weapon,
            "weapon_label": WEAPONS[self.weapon]["label"] if self.weapon else None,
            "quantity": self.quantity,
            "enhance_value": self.enhance_value,
            "amount": self.amount,
            "enhance_pressed": self.enhance_pressed,
            "steps": list(self.steps),
            "attempts": dict(self.attempts),
        }
