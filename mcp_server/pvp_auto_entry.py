"""Bounded state machine for the daily Mirror Wars auto-settings entry.

Pure decision logic. The MCP layer supplies observations (which also contain
the action to take) and performs every input, so this module can be tested
offline without a game window. No coordinates or game words are hard-coded
here beyond the OCR text labels used by ``classify``.
"""
from __future__ import annotations

import time

# Per-action waiting budget, in seconds. A single cheap OCR read costs about
# 1.4-2.1 s on a 2560x1476 client, so short 3-8 s windows are never enough.
BUDGETS = {
    "open_collection": 20.0,
    "enter_mirror_wars": 35.0,
    "dismiss_pvp_notice": 15.0,
    "walk_to_pre_battle": 18.0,
    "open_auto_settings": 18.0,
    "drag_shelf": 14.0,
    "drag_row": 14.0,
}

# One-shot actions are never retried: entering a cassette and pressing WASD
# have side effects. Drags and entry-notice dismissals are bounded instead.
LIMITS = {
    "open_collection": 1,
    "enter_mirror_wars": 1,
    "dismiss_pvp_notice": 3,
    "walk_to_pre_battle": 1,
    "open_auto_settings": 1,
    "drag_shelf": 6,
    "drag_row": 3,
}

PVP_NOTICE_MARKERS = (
    "赛季奖励", "赛季结算", "上赛季", "奖励已发放",
    "恭喜晋级", "段位下滑", "段位变更", "段位已", "当前段位",
)


def norm(text) -> str:
    return "".join(str(text).lower().split())


def classify(texts) -> str:
    """Identify a page from OCR strings read from top/bottom (and optionally centre).

    Match by substring: the client often fuses several labels into one OCR box,
    e.g. "未进入名次1胜利分2398". Order matters: the settings dialog is drawn
    over the pre-battle screen, so its exclusive labels must be checked first.
    """
    items = [norm(t) for t in texts]

    def has(word: str) -> bool:
        return any(word in t for t in items)

    if has("仅使用免费鲜血鸡尾酒") and has("自动跳过战斗"):
        return "auto_settings"
    if has("阵形设置") and has("自动战斗"):
        return "pre_battle"
    if has("游戏卡珍藏集"):
        return "collection"
    if has("赛季") and has("胜利分"):
        return "tavern"
    if any(has(marker) for marker in PVP_NOTICE_MARKERS):
        return "pvp_notice"
    if has("返回战场") or (has("任务") and has("成就") and has("商店")):
        return "home"
    return "unknown"


class EntryFlow:
    def __init__(self, observe, act, *, clock=time.monotonic,
                 pause=time.sleep, timeout: float = 180.0):
        self.observe = observe
        self.act = act
        self.clock = clock
        self.pause = pause
        self.timeout = min(max(float(timeout), 30.0), 300.0)

    def run(self) -> dict:
        started = self.clock()
        deadline = started + self.timeout
        steps: list[str] = []
        counts: dict[str, int] = {}
        grace = started + 25.0          # loading frames before the first action
        settle = 0.0                    # let an animation start before re-reading
        pending_target = None           # two agreeing reads before a cassette click
        stage = "initial"
        last: dict = {}

        def out(ok: bool, reason: str) -> dict:
            return {
                "ok": ok,
                "reason": reason,
                "stage": stage,
                "steps": steps,
                "attempts": counts,
                "elapsed": round(self.clock() - started, 2),
                "battle_started": False,
                "daily_task_completed": False,
                "state": last,
            }

        try:
            for _ in range(96):
                now = self.clock()
                if now >= deadline:
                    return out(False, "timeout")
                if now < settle:
                    self.pause(min(0.25, max(0.0, settle - now)))
                    continue

                obs = self.observe()
                last = {k: obs.get(k) for k in ("page", "visible_sections", "client_size")}
                stage = obs.get("page", "unknown")
                if stage == "auto_settings":
                    return out(True, "auto_settings_ready")

                action = obs.get("action") or {"kind": "wait"}
                if action["kind"] == "wait":
                    if self.clock() >= grace:
                        return out(False, obs.get("reason", "unrecognized_page"))
                    self.pause(min(0.3, max(0.0, deadline - self.clock())))
                    continue

                tag = action.get("tag", action["kind"])

                # The cartridge cover is only clicked after two agreeing label
                # reads, so scroll momentum cannot move the target under the cursor.
                if tag == "enter_mirror_wars":
                    point = (action["x"], action["y"])
                    if (pending_target is None
                            or max(abs(point[i] - pending_target[i]) for i in (0, 1)) > 0.012):
                        pending_target = point
                        settle = min(deadline, self.clock() + 0.8)
                        continue
                else:
                    pending_target = None

                cap = LIMITS.get(tag, 1)
                if counts.get(tag, 0) >= cap:
                    if self.clock() >= grace:
                        return out(False, f"{stage}_did_not_advance")
                    self.pause(min(0.3, max(0.0, deadline - self.clock())))
                    continue

                counts[tag] = counts.get(tag, 0) + 1
                self.act(action)
                steps.append(tag)
                grace = min(deadline, self.clock() + BUDGETS.get(tag, 15.0))
                settle = min(deadline, self.clock() + 1.2)
            return out(False, "step_limit")
        except Exception as exc:
            result = out(False, "entry_failed")
            result["message"] = str(exc)
            return result
