"""Bounded automation for the daily event Challenge 15 quick-battle (魔兽日常).

Pure decision logic. The MCP layer supplies a *driver* (observation, clicks)
so this module runs offline with a fake driver and no game window.

SC's rules (taught 2026-12-27):

  1. Enter the current event from the lower-right front-page banner
     (「魔兽追踪者解锁」) -> Event Hub -> 「挑战战斗」.
  2. ONLY do **挑战战斗15** (highest reward). If 挑战战斗15 is not unlocked/
     selected, or the 「快速战斗」 button is greyed out (disabled), or daily
     AP is already 0/5, do NOT fight any lower stage — leave cleanly and
     return to the front page.
  3. Open 「快速战斗」 -> verify 「挑战战斗15」 -> click 「MAX」 -> click
     「战斗」 -> dismiss 「REWARD」 -> back x2 -> front page.
"""
from __future__ import annotations

import re
import time

TARGET_STAGE = "挑战战斗15"

POINTS = {
    "event_banner": (0.8734, 0.7520),
    "challenge_entry": (0.4509, 0.8000),
    "quick_battle": (0.5969, 0.9197),
    "modal_max": (0.6096, 0.5488),
    "modal_cancel": (0.4195, 0.7449),
    "modal_battle": (0.5422, 0.7449),
    "reward_dismiss": (0.5000, 0.6100),
    "back": (0.0890, 0.0470),
}

BUDGETS = {
    "open_event": 14.0,
    "open_challenge": 16.0,
    "open_modal": 10.0,
    "battle": 18.0,
    "dismiss_reward": 10.0,
    "back": 12.0,
}

FRONT_MARKERS = ("我的小屋", "好友", "公会")
EVENT_HUB_MARKERS = ("普通战斗", "魔兽追踪者", "活动商店")
REWARD_MARKERS = ("点击画面即可返回", "获得1种", "获得2种", "获得3种")


def norm(text) -> str:
    return "".join(str(text).lower().split())


def _hit(texts, markers) -> bool:
    for raw in texts:
        item = norm(raw)
        if not item:
            continue
        for marker in markers:
            key = norm(marker)
            if key in item and len(item) <= len(key) + 4:
                return True
    return False


def parse_ap(texts) -> tuple[int, int] | None:
    """Parse '5/5' or '0/5' from top-bar OCR boxes -> (current, limit)."""
    for raw in texts:
        m = re.fullmatch(r"(\d+)\s*/\s*(\d+)", str(raw).strip())
        if m:
            cur, lim = int(m.group(1)), int(m.group(2))
            if 0 <= cur <= 99 and 1 <= lim <= 99:
                return cur, lim
    return None


def parse_battle_count(texts) -> int | None:
    """Parse '战斗5次奖励' or '战斗5' -> 5."""
    for raw in texts:
        s = norm(raw)
        m = re.search(r"战斗(\d+)次奖励", s)
        if m:
            return int(m.group(1))
    for raw in texts:
        s = norm(raw)
        m = re.fullmatch(r"战斗(\d+)", s)
        if m:
            return int(m.group(1))
    return None


def classify(texts) -> str:
    """Identify the current page from one frame's OCR boxes."""
    items = [str(t) for t in texts]
    joined = [norm(t) for t in items]

    def has(word: str) -> bool:
        key = norm(word)
        return any(key in t for t in joined)

    if any(has(m) for m in REWARD_MARKERS) or (has("reward") and has("获得")):
        return "reward"
    if has("快速战斗") and (has("仅使用免费活动ap") or has("反复奖励")
                         or (any(t == "min" for t in joined) and any(t == "max" for t in joined))):
        return "quick_modal"
    if has("挑战战斗") and any(has(m) for m in EVENT_HUB_MARKERS):
        return "event_hub"
    if has("挑战战斗") and (has("活动服装") or has("活动还剩") or has("快速战斗")):
        return "challenge"
    if _hit(items, FRONT_MARKERS):
        return "front"
    return "unknown"


class EventChallengeFlow:
    """Linear checkpoint runner for Event Challenge 15 quick-battle."""

    def __init__(self, driver, *, clock=time.monotonic, pause=time.sleep,
                 timeout: float = 180.0, stop_before_battle: bool = False):
        self.driver = driver
        self.clock = clock
        self.pause = pause
        self.timeout = min(max(float(timeout), 40.0), 360.0)
        self.stop_before_battle = bool(stop_before_battle)
        self.steps: list[str] = []
        self.attempts: dict[str, int] = {}
        self.stage_title: str | None = None
        self.ap_before: tuple[int, int] | None = None
        self.quick_battle_lit: bool | None = None
        self.battle_count: int | None = None
        self.battle_pressed = False

    def _observe(self) -> dict:
        return self.driver.observe()

    def _click(self, name: str) -> None:
        self.attempts[name] = self.attempts.get(name, 0) + 1
        self.driver.click(name)
        self.steps.append(name)

    def _wait_page(self, want: str | tuple[str, ...], *, tries: int = 8,
                   budget: float = 12.0) -> dict | None:
        targets = (want,) if isinstance(want, str) else tuple(want)
        end = self.clock() + budget
        for _ in range(max(1, tries)):
            obs = self._observe()
            if obs.get("page") in targets:
                return obs
            if self.clock() >= end:
                break
            self.pause(self.driver.settle_seconds)
        return None

    def _return_front(self) -> bool:
        blanks = 0
        for _ in range(8):
            page = self._observe().get("page")
            if page == "front":
                return True
            if page == "unknown":
                blanks += 1
                if blanks >= 4:
                    return False
                self.pause(self.driver.settle_seconds)
                continue
            blanks = 0
            if page == "quick_modal":
                self._click("modal_cancel")
            elif page == "reward":
                self._click("reward_dismiss")
            else:
                self._click("back")
            self.pause(self.driver.settle_seconds)
        return False

    def _out(self, ok: bool, reason: str, stage: str) -> dict:
        return {
            "ok": ok,
            "reason": reason,
            "stage": stage,
            "stage_title": self.stage_title,
            "ap_before": list(self.ap_before) if self.ap_before else None,
            "quick_battle_lit": self.quick_battle_lit,
            "battle_count": self.battle_count,
            "battle_pressed": self.battle_pressed,
            "steps": list(self.steps),
            "attempts": dict(self.attempts),
        }

    def run(self) -> dict:
        started = self.clock()
        deadline = started + self.timeout
        stage = "start"
        try:
            obs = self._observe()
            page = obs.get("page")
            if page == "unknown":
                obs = self._wait_page(
                    ("front", "event_hub", "challenge", "quick_modal"),
                    budget=10.0,
                )
                if obs is None:
                    return self._out(False, "unrecognized_page", stage)
                page = obs.get("page")

            if page == "front":
                stage = "open_event"
                if not obs.get("has_event_banner", True):
                    return self._out(False, "event_banner_not_found", stage)
                self._click("event_banner")
                obs = self._wait_page("event_hub", budget=BUDGETS["open_event"])
                if obs is None:
                    if self._observe().get("page") == "front":
                        self._click("event_banner")
                        obs = self._wait_page("event_hub", budget=BUDGETS["open_event"])
                    if obs is None:
                        return self._out(False, "event_hub_not_confirmed", stage)
                page = "event_hub"

            if page == "event_hub":
                stage = "open_challenge"
                self._click("challenge_entry")
                obs = self._wait_page("challenge", tries=10, budget=BUDGETS["open_challenge"])
                if obs is None:
                    if self._observe().get("page") == "event_hub":
                        self._click("challenge_entry")
                        obs = self._wait_page("challenge", tries=10, budget=BUDGETS["open_challenge"])
                    if obs is None:
                        return self._out(False, "challenge_not_confirmed", stage)
                page = "challenge"

            if page == "challenge":
                stage = "check_challenge15"
                self.ap_before = obs.get("ap")
                self.stage_title = obs.get("stage_title")
                self.quick_battle_lit = obs.get("quick_battle_lit")

                if self.ap_before is not None and self.ap_before[0] <= 0:
                    self._return_front()
                    return self._out(True, "no_ap_remaining", stage)

                if not self.stage_title or TARGET_STAGE not in norm(self.stage_title):
                    self._return_front()
                    return self._out(True, "challenge15_not_available", stage)

                if self.quick_battle_lit is False:
                    self._return_front()
                    return self._out(True, "challenge15_not_available", stage)

                stage = "open_modal"
                self._click("quick_battle")
                obs = self._wait_page("quick_modal", budget=BUDGETS["open_modal"])
                if obs is None:
                    if self._observe().get("page") == "challenge":
                        self._click("quick_battle")
                        obs = self._wait_page("quick_modal", budget=BUDGETS["open_modal"])
                    if obs is None:
                        return self._out(False, "modal_not_confirmed", stage)
                page = "quick_modal"

            if page != "quick_modal":
                return self._out(False, "unrecognized_page", stage)

            stage = "set_max"
            modal_stage = obs.get("modal_stage") or self.stage_title
            if not modal_stage or TARGET_STAGE not in norm(modal_stage):
                self._click("modal_cancel")
                self._return_front()
                return self._out(False, "modal_stage_mismatch", stage)

            self._click("modal_max")
            self.pause(self.driver.settle_seconds)
            obs = self._observe()
            self.battle_count = obs.get("battle_count")
            if (self.battle_count is None
                    or (self.ap_before and self.ap_before[0] > 1 and self.battle_count <= 1)):
                self._click("modal_max")
                self.pause(self.driver.settle_seconds)
                obs = self._observe()
                self.battle_count = obs.get("battle_count")

            if not self.battle_count or self.battle_count <= 0:
                self._click("modal_cancel")
                self._return_front()
                return self._out(False, "battle_count_unreadable", stage)

            if self.stop_before_battle:
                return self._out(True, "modal_ready", "stop_before_battle")

            stage = "battle"
            if self.clock() >= deadline:
                return self._out(False, "timeout", stage)

            # Fresh verification immediately before spending AP.
            check = self._observe()
            if (check.get("page") != "quick_modal"
                    or TARGET_STAGE not in norm(check.get("modal_stage") or "")
                    or not check.get("battle_count")):
                return self._out(False, "modal_changed", stage)

            self._click("modal_battle")
            self.battle_pressed = True
            obs = self._wait_page(("reward", "challenge"), tries=6, budget=BUDGETS["battle"])
            if obs is None:
                # If the click was swallowed and the modal is STILL open with
                # unchanged AP, allow one clean retry.
                still = self._observe()
                if (still.get("page") == "quick_modal"
                        and still.get("ap") == self.ap_before):
                    self._click("modal_battle")
                    obs = self._wait_page(("reward", "challenge"), tries=8, budget=BUDGETS["battle"])
                if obs is None:
                    return self._out(False, "reward_not_shown", stage)

            if obs.get("page") == "reward":
                stage = "dismiss_reward"
                self._click("reward_dismiss")
                if self._wait_page("challenge", budget=BUDGETS["dismiss_reward"]) is None:
                    self._click("reward_dismiss")
                    self._wait_page("challenge", budget=BUDGETS["dismiss_reward"])

            stage = "back_to_front"
            if not self._return_front():
                return self._out(False, "front_not_restored", stage)

            return self._out(True, "event_challenge_complete", stage)
        except Exception as exc:  # noqa: BLE001
            failed = self._out(False, "event_challenge_failed", stage)
            failed["message"] = str(exc)
            return failed
