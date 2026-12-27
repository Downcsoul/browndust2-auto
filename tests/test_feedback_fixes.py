"""Regression tests for user-feedback fixes (2026-12-14 ~ 12-26 runs)."""
from __future__ import annotations

import inspect
import random
import sys
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

MCP_DIR = Path(__file__).resolve().parents[1] / "mcp_server"
sys.path.insert(0, str(MCP_DIR))

import craft_daily  # noqa: E402
import daily_game_io  # noqa: E402
import pvp_auto_entry  # noqa: E402
import refine_daily  # noqa: E402
import settlement_daily  # noqa: E402


class SettlementDragDurationTests(unittest.TestCase):
    def test_settlement_drag_includes_duration_and_screen_act_defaults(self):
        actions = []

        class Clock:
            t = 0.0

            def now(self):
                self.t += 1.0
                return self.t

        clock = Clock()
        scrolled = {"done": False}

        def observe():
            if not scrolled["done"]:
                return {
                    "page": "dialog",
                    "client_size": [2560, 1476],
                    "dialog": {
                        "title": True,
                        "rows": {
                            "火之洞穴": {"x": 0.35, "y": 0.39, "attr": "火"},
                            "水之洞穴": {"x": 0.35, "y": 0.48, "attr": "水"},
                            "风之洞穴": {"x": 0.35, "y": 0.57, "attr": "风"},
                            "光明洞穴": {"x": 0.35, "y": 0.66, "attr": "光"},
                        },
                        "counts": [
                            {"attr": "火", "count": 5000},
                            {"attr": "水", "count": 4000},
                            {"attr": "风", "count": 3000},
                            {"attr": "光", "count": 2000},
                            {"attr": "暗", "count": 1706},
                        ],
                        "selected": "光",
                        "hard": True,
                    },
                }
            return {
                "page": "settlement",
                "client_size": [2560, 1476],
                "rows": {
                    "哥布林遗迹": {"title_y": 0.30, "diff_y": 0.33, "diff_x": 0.17, "diff_text": "哥布林遗迹·极难", "attr": None, "level": "极难"},
                    "圣石洞穴": {"title_y": 0.50, "diff_y": 0.53, "diff_x": 0.17, "diff_text": "黑暗洞穴·极难", "attr": "暗", "level": "极难"},
                },
                "buttons": [
                    {"kind": "max", "x": 0.84, "y": 0.33},
                    {"kind": "max", "x": 0.84, "y": 0.53},
                ],
                "counts": [
                    {"count": 30, "y": 0.30},
                    {"count": 20, "y": 0.50},
                ],
            }

        def act(action):
            actions.append(action)
            if action["kind"] == "drag":
                scrolled["done"] = True
            return {"performed": True}

        flow = settlement_daily.SettlementFlow(
            observe, act, attribute="暗", run=False,
            clock=clock.now, pause=lambda _s: None,
        )
        out = flow.run()
        self.assertTrue(out["ok"], out)
        drags = [a for a in actions if a["kind"] == "drag"]
        self.assertEqual(len(drags), 1)
        self.assertIn("duration", drags[0])
        self.assertGreater(drags[0]["duration"], 0)

        import server  # noqa: E402
        with mock.patch.object(server.win_input, "drag") as m_drag:
            ctx = {"left": 0, "top": 0, "width": 2560, "height": 1476}
            server._screen_act(ctx, {"kind": "drag", "x1": 100, "y1": 200, "x2": 100, "y2": 100})
            m_drag.assert_called_once_with(100, 200, 100, 100, duration=0.6)


class CraftDailyFixesTests(unittest.TestCase):
    def test_detect_n_row_rejects_dull_ur_green_art_and_non_uniform_blobs(self):
        img = Image.new("RGB", (1280, 738), (28, 32, 42))
        d = ImageDraw.Draw(img)
        # Dull greenish tints (G=130, R=105, B=105) that previously triggered false positives
        for col in range(8):
            bx = int((0.4288 + col * 0.0657) * 1280)
            by = int(0.30 * 738)
            d.rectangle([bx - 5, by - 6, bx + 5, by + 6], fill=(105, 130, 105))
        self.assertIsNone(craft_daily.detect_n_row(img))

        # Non-uniform bright green shapes (random item art)
        img2 = Image.new("RGB", (1280, 738), (28, 32, 42))
        d2 = ImageDraw.Draw(img2)
        sizes = [(3, 14), (18, 4), (4, 15), (20, 5), (3, 13), (19, 4), (4, 14), (17, 5)]
        for col, (sw, sh) in enumerate(sizes):
            bx = int((0.4288 + col * 0.0657) * 1280)
            by = int(0.30 * 738)
            d2.rectangle([bx - sw // 2, by - sh // 2, bx + sw // 2, by + sh // 2], fill=(60, 220, 70))
        self.assertIsNone(craft_daily.detect_n_row(img2))

    def test_craft_entry_retry_and_wrong_cell_recovery(self):
        from test_craft_daily import FakeGame

        game = FakeGame(sword_qty=2000)
        swallowed = {"craft_entry": True}
        drags = {"n": 0}
        orig_click = game.click
        orig_drag = game.drag_up
        orig_observe = game.observe

        def click(name):
            if name == "craft_entry" and swallowed["craft_entry"]:
                swallowed["craft_entry"] = False
                game.clicks.append(name)
                return  # swallowed! stays on equipment
            orig_click(name)

        def drag_up():
            drags["n"] += 1
            orig_drag()

        def observe():
            obs = orig_observe()
            if obs.get("page") == "detail" and drags["n"] == 0:
                # Simulated false-positive UR item before force-scroll
                obs["title"] = "UR 不死黄金甲"
            return obs

        game.click = click
        game.drag_up = drag_up
        game.observe = observe
        game.find_n_row = lambda: {"n_cell_sword": (0.4059, 0.35), "n_cell_staff": (0.4715, 0.35)}
        game.clear_dynamic_points = lambda: None

        out = craft_daily.CraftDailyFlow(game).run()
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["reason"], "equip_craft_complete")
        self.assertEqual(game.clicks.count("craft_entry"), 2)
        self.assertGreaterEqual(drags["n"], 1)


class RefineDailyFixesTests(unittest.TestCase):
    def test_swallowed_refine_clicks_retry_once(self):
        from test_refine_daily import FakeGame

        game = FakeGame()
        swallowed = {"cell": True, "detail_refine": True, "cont_refine": True}
        orig_click = game.click
        orig_click_cell = game.click_cell

        def click_cell(col, row):
            if swallowed["cell"]:
                swallowed["cell"] = False
                return  # swallowed! stays on equipment
            orig_click_cell(col, row)

        def click(name):
            if name in swallowed and swallowed[name]:
                swallowed[name] = False
                game.clicks.append(name)
                return  # swallowed!
            orig_click(name)

        game.click = click
        game.click_cell = click_cell

        out = refine_daily.RefineDailyFlow(game, rng=random.Random(7)).run()
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["reason"], "refine_daily_complete")
        self.assertEqual(game.clicks.count("detail_refine"), 2)
        self.assertEqual(game.clicks.count("cont_refine"), 2)
        self.assertAlmostEqual(refine_daily.POINTS["target_plus"][1], 0.6491, places=4)


class HouseGameIOFixesTests(unittest.TestCase):
    def test_enter_house_ignores_animated_banner_boxes_outside_top_keys(self):
        from test_daily_game_io import Fake, box

        f = Fake()
        # Add a middle/bottom animated event banner box to OCR
        f.boxes = list(f.boxes) + [box("限时活动倒计时", 0.40, 0.70)]
        frame = f.io.observe()
        action = f.action(frame)
        # Mutate the animated banner region completely; top HOME_KEYS & icon stay intact
        ImageDraw.Draw(f.image).rectangle((390, 690, 630, 750), fill="black")
        receipt = f.io.act(action)
        self.assertTrue(receipt["performed"], receipt)


class PvpNoticeFixesTests(unittest.TestCase):
    def test_classify_and_dismiss_pvp_notice(self):
        self.assertEqual(pvp_auto_entry.classify(["赛季奖励", "确认"]), "pvp_notice")
        self.assertEqual(pvp_auto_entry.classify(["段位下滑", "钻石II", "确认"]), "pvp_notice")
        self.assertEqual(pvp_auto_entry.classify(["恭喜晋级", "确认"]), "pvp_notice")
        self.assertEqual(pvp_auto_entry.classify(["第12赛季", "胜利分2400"]), "tavern")

        pages = [
            {"page": "pvp_notice", "action": {"kind": "click", "tag": "dismiss_pvp_notice", "x": 0.5, "y": 0.9}},
            {"page": "tavern", "action": {"kind": "hold_a_s", "tag": "walk_to_pre_battle"}},
            {"page": "pre_battle", "action": {"kind": "click", "tag": "open_auto_settings", "x": 0.8, "y": 0.9}},
            {"page": "auto_settings"},
        ]
        idx = {"i": 0}
        now = {"t": 0.0}

        def clock():
            now["t"] += 2.0
            return now["t"]

        def observe():
            return pages[min(idx["i"], len(pages) - 1)]

        def act(_action):
            idx["i"] += 1

        out = pvp_auto_entry.EntryFlow(observe, act, clock=clock, pause=lambda _s: None).run()
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["reason"], "auto_settings_ready")
        self.assertEqual(out["steps"][0], "dismiss_pvp_notice")


class DailyMarkerSignatureTests(unittest.TestCase):
    def test_craft_and_refine_accept_force_flag(self):
        import server  # noqa: E402

        craft_sig = inspect.signature(server.daily_equip_craft_bd2)
        refine_sig = inspect.signature(server.daily_refine_bd2)
        self.assertIn("force", craft_sig.parameters)
        self.assertIn("force", refine_sig.parameters)
        self.assertIs(craft_sig.parameters["force"].default, False)
        self.assertIs(refine_sig.parameters["force"].default, False)


if __name__ == "__main__":
    unittest.main()
