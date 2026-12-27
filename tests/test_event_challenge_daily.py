"""Offline tests for event_challenge_daily (魔兽日常 · 活动挑战战斗15快速战斗)."""
from __future__ import annotations

import inspect
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp_server"))
import event_challenge_daily as m


class FakeEventGame:
    settle_seconds = 0.0

    def __init__(self, *, start="front", has_banner=True, ap=(5, 5),
                 stage_title="挑战战斗15", quick_lit=True, swallow_battle=False):
        self.page = start
        self.has_banner = has_banner
        self.ap = ap
        self.stage_title = stage_title
        self.quick_lit = quick_lit
        self.swallow_battle = swallow_battle
        self.battle_count = 1
        self.clicks = []
        self.battles_run = 0

    def observe(self):
        obs = {"page": self.page, "ap": self.ap}
        if self.page == "front":
            obs["has_event_banner"] = self.has_banner
        elif self.page == "challenge":
            obs["stage_title"] = self.stage_title
            obs["quick_battle_lit"] = self.quick_lit
        elif self.page == "quick_modal":
            obs["modal_stage"] = self.stage_title
            obs["battle_count"] = self.battle_count
        return obs

    def click(self, name):
        self.clicks.append(name)
        if name == "event_banner":
            self.page = "event_hub"
        elif name == "challenge_entry":
            self.page = "challenge"
        elif name == "quick_battle":
            self.page = "quick_modal"
            self.battle_count = 1
        elif name == "modal_max":
            self.battle_count = self.ap[0]
        elif name == "modal_cancel":
            self.page = "challenge"
        elif name == "modal_battle":
            if self.swallow_battle:
                self.swallow_battle = False
                return
            self.battles_run += 1
            self.ap = (0, self.ap[1])
            self.quick_lit = False
            self.page = "reward"
        elif name == "reward_dismiss":
            self.page = "challenge"
        elif name == "back":
            self.page = {"challenge": "event_hub", "event_hub": "front"}.get(self.page, "front")


class ClassifyAndParseTests(unittest.TestCase):
    def test_classify_pages(self):
        self.assertEqual(m.classify(["我的小屋", "好友", "公会"]), "front")
        self.assertEqual(m.classify(["帮助", "剧情", "普通战斗", "挑战战斗", "魔兽追踪者"]), "event_hub")
        self.assertEqual(m.classify(["挑战战斗", "活动服装", "活动还剩3天", "5/5"]), "challenge")
        self.assertEqual(m.classify(["快速战斗", "挑战战斗15", "仅使用免费活动AP", "MIN", "MAX"]), "quick_modal")
        self.assertEqual(m.classify(["REWARD", "获得1种", "点击画面即可返回。"]), "reward")
        self.assertEqual(m.classify(["未知"]), "unknown")

    def test_parsers(self):
        self.assertEqual(m.parse_ap(["活动还剩3天", "25,000", "5/5"]), (5, 5))
        self.assertEqual(m.parse_ap(["0/5"]), (0, 5))
        self.assertIsNone(m.parse_ap(["25,000"]))
        self.assertEqual(m.parse_battle_count(["战斗5次奖励", "战斗5"]), 5)
        self.assertEqual(m.parse_battle_count(["战斗1"]), 1)


class FlowTests(unittest.TestCase):
    def test_happy_path_challenge15(self):
        game = FakeEventGame()
        out = m.EventChallengeFlow(game).run()
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["reason"], "event_challenge_complete")
        self.assertEqual(out["battle_count"], 5)
        self.assertTrue(out["battle_pressed"])
        self.assertEqual(game.battles_run, 1)
        self.assertEqual(game.page, "front")

    def test_grey_quick_battle_skips_cleanly(self):
        game = FakeEventGame(quick_lit=False)
        out = m.EventChallengeFlow(game).run()
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["reason"], "challenge15_not_available")
        self.assertFalse(out["battle_pressed"])
        self.assertEqual(game.battles_run, 0)
        self.assertEqual(game.page, "front")

    def test_non_15_stage_skips_cleanly(self):
        game = FakeEventGame(stage_title="挑战战斗14")
        out = m.EventChallengeFlow(game).run()
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["reason"], "challenge15_not_available")
        self.assertFalse(out["battle_pressed"])
        self.assertEqual(game.battles_run, 0)
        self.assertEqual(game.page, "front")

    def test_zero_ap_returns_no_ap_remaining(self):
        game = FakeEventGame(ap=(0, 5), quick_lit=False)
        out = m.EventChallengeFlow(game).run()
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["reason"], "no_ap_remaining")
        self.assertFalse(out["battle_pressed"])
        self.assertEqual(game.page, "front")

    def test_stop_before_battle(self):
        game = FakeEventGame()
        out = m.EventChallengeFlow(game, stop_before_battle=True).run()
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["reason"], "modal_ready")
        self.assertEqual(out["battle_count"], 5)
        self.assertFalse(out["battle_pressed"])
        self.assertEqual(game.battles_run, 0)

    def test_swallowed_battle_click_retries_once(self):
        game = FakeEventGame(swallow_battle=True)
        out = m.EventChallengeFlow(game).run()
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["reason"], "event_challenge_complete")
        self.assertEqual(game.clicks.count("modal_battle"), 2)
        self.assertEqual(game.battles_run, 1)

    def test_mcp_tool_signature(self):
        import server

        sig = inspect.signature(server.daily_event_challenge_bd2)
        for param in ("timeout", "dry_run", "stop_before_battle", "force"):
            self.assertIn(param, sig.parameters)


if __name__ == "__main__":
    unittest.main()
