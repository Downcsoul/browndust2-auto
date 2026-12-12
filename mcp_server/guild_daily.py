"""Bounded state machine for the daily guild visit (taught 2026-12-01).

Pure decision logic. The MCP layer supplies observations (which also contain
the action to take) and performs every input, so this module can be tested
offline without a game window. The whole daily task has exactly two steps:
open 公会 from the front page (the game signs in automatically), then return
to the front page. No reward claim, no guild shop, no membership action.
"""
from __future__ import annotations

import time

# Per-action waiting budget, in seconds. A cheap OCR read of the top/bottom
# bands costs about 1.4-2.1 s on a 2560x1476 client.
BUDGETS = {
    "enter_guild": 18.0,
    "leave_guild": 18.0,
}

# The guild icon opens a page; the back arrow may need a second click when the
# sign-in reward presentation consumes the first one. Both stay bounded.
LIMITS = {
    "enter_guild": 2,
    "leave_guild": 3,
}

# Page labels verified on the 2560x1476 client (top band 0..0.22h, bottom
# band 0.86..0.98h). Guild markers are deliberately strong: the guild chat
# log can contain ordinary words that also appear on the front page.
FRONT_MARKERS = ("我的小屋", "好友")
GUILD_MARKERS = (
    "公会商店", "公会成员", "自动翻译", "聊天", "按最近登录",
    "公告事项", "进入公会联合战", "请输入消息",
)
NOTICE_MARKERS = ("签到成功", "奖励已发放至邮箱")


def norm(text) -> str:
    return "".join(str(text).lower().split())


def _hit(texts, markers) -> bool:
    """Conservative box-level match: a marker buried in a long chat line is not a page label."""
    for raw in texts:
        item = norm(raw)
        if not item:
            continue
        for marker in markers:
            key = norm(marker)
            if key in item and len(item) <= len(key) + 2:
                return True
    return False


def classify(texts) -> str:
    """Identify front / guild / unknown from top and bottom OCR boxes.

    Guild markers are checked first: chat lines on the guild page may contain
    words such as 好友, which must not be mistaken for the front page.
    """
    items = [str(text) for text in texts]
    if _hit(items, GUILD_MARKERS):
        return "guild"
    if _hit(items, FRONT_MARKERS):
        return "front"
    return "unknown"


def has_notice(texts) -> bool:
    """Best-effort: the sign-in reward presentation is visible only on the day's first visit."""
    return _hit([str(text) for text in texts], NOTICE_MARKERS)


class GuildDailyFlow:
    def __init__(self, observe, act, *, clock=time.monotonic,
                 pause=time.sleep, timeout: float = 60.0):
        self.observe = observe
        self.act = act
        self.clock = clock
        self.pause = pause
        self.timeout = min(max(float(timeout), 30.0), 180.0)

    def run(self) -> dict:
        started = self.clock()
        deadline = started + self.timeout
        steps: list[str] = []
        counts: dict[str, int] = {}
        grace = started + 20.0          # loading frames before the first action
        settle = 0.0                   # let an animation start before re-reading
        stage = "initial"
        visited_guild = False
        notice_seen = False
        last: dict = {}

        def out(ok: bool, reason: str) -> dict:
            return {
                "ok": ok,
                "reason": reason,
                "stage": stage,
                "steps": steps,
                "attempts": counts,
                "elapsed": round(self.clock() - started, 2),
                "guild_page_confirmed": visited_guild,
                "front_confirmed": bool(ok and stage == "front"),
                "checkin_notice_seen": notice_seen,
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
                notice_seen = notice_seen or bool(obs.get("checkin_notice_seen"))
                if stage == "guild":
                    visited_guild = True
                elif stage == "front" and visited_guild:
                    return out(True, "guild_visit_complete")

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
            failed = out(False, "guild_visit_failed")
            failed["message"] = str(exc)
            return failed
