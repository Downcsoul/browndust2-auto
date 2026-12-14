"""每日装备制作决策层测试；不截图游戏、不加载 OCR、不碰真实素材。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp_server"))
import craft_daily as m


class FakeGame:
    """最小可用的装备制作页面机：只实现 craft_daily 会用到的那几条边。"""

    settle_seconds = 0.0

    def __init__(self, *, sword_qty=2000, staff_qty=2000, enhance=7,
                 autodismantle=False, amount=580000, start="front",
                 sword_title="N 佣兵剑"):
        self.page = start
        self.sword_qty = sword_qty
        self.staff_qty = staff_qty
        self.enhance = enhance
        self.dismantle_on = autodismantle
        self.amount_value = amount
        self.sword_title = sword_title
        self.current = None
        self.quantity = None
        self.clicks = []
        self.enhanced = False

    # -- inputs ----------------------------------------------------------
    def click(self, name):
        self.clicks.append(name)
        if name == "bag":
            self.page = "bag"
        elif name == "helmet":
            self.page = "equipment"
        elif name == "craft_entry":
            self.page = "list"
        elif name == "n_cell_sword":
            self.current, self.quantity = "sword", None
            self.page = "detail"
        elif name == "n_cell_staff":
            self.current, self.quantity = "staff", None
            self.page = "detail"
        elif name == "max":
            self.quantity = (self.sword_qty if self.current == "sword"
                             else self.staff_qty)
        elif name == "settings":
            self.page = "settings"
        elif name == "cancel":
            self.page = "detail"
        elif name == "enh_plus":
            self.enhance += 1
        elif name == "enh_minus":
            self.enhance -= 1
        elif name == "toggle":
            self.dismantle_on = not self.dismantle_on
        elif name == "enhance":
            self.enhanced = True
            self.page = "result"
        elif name == "confirm":
            self.page = "detail"
        elif name == "back_detail":
            self.page = "list"
        elif name in ("back_list", "back_equipment"):
            self.page = {"list": "equipment", "equipment": "front",
                         "bag": "front"}.get(self.page, self.page)
        else:
            raise AssertionError(f"unexpected click {name}")

    def drag_up(self):
        self.clicks.append("drag_up")

    # -- observation -----------------------------------------------------
    def observe(self):
        obs = {"page": self.page, "client_size": [2560, 1476]}
        if self.page == "detail":
            name = m.WEAPONS[self.current]["name"] if self.current else ""
            obs["title"] = self.sword_title if self.current == "sword" else f"N {name}"
            obs["quantity"] = self.quantity
        return obs

    def enhance_value(self):
        return self.enhance

    def autodismantle(self):
        return self.dismantle_on

    def amount(self):
        return self.amount_value


def run(game, **kwargs):
    return m.CraftDailyFlow(game, **kwargs).run()


class ClassifyTest(unittest.TestCase):
    def test_pages(self):
        self.assertEqual(m.classify(["我的小屋", "经营管理"]), "front")
        self.assertEqual(m.classify(["消耗品 219/250", "道具分类"]), "bag")
        self.assertEqual(m.classify(["装备 421/500", "装备制作", "一键强化",
                                     "一键分解"]), "equipment")
        self.assertEqual(m.classify(["装备制作 传说", "查看详情"]), "list")
        self.assertEqual(m.classify(["所需材料", "强化设置", "制作"]), "detail")
        self.assertEqual(m.classify(["单个目标强化值", "自动分解"]), "settings")
        self.assertEqual(m.classify(["强化结果", "总消耗费用"]), "result")
        self.assertEqual(m.classify(["完全陌生的画面"]), "unknown")


class ParseTest(unittest.TestCase):
    def test_count(self):
        self.assertEqual(m.parse_count("465个"), 465)
        self.assertEqual(m.parse_count("2,000个"), 2000)
        self.assertIsNone(m.parse_count("无"))

    def test_money(self):
        self.assertEqual(m.parse_money("580K"), 580000)
        self.assertEqual(m.parse_money("1,000,000"), 1000000)
        self.assertEqual(m.parse_money("290"), 290)
        self.assertIsNone(m.parse_money("个"))


class RuleTest(unittest.TestCase):
    def test_sword_first_until_full_batch(self):
        self.assertFalse(m.want_staff(2000))
        self.assertTrue(m.want_staff(465))
        self.assertTrue(m.want_staff(None))

    def test_adjust_up_and_down(self):
        self.assertEqual(m.enhance_adjust(3), ["enh_plus"] * 4)
        self.assertEqual(m.enhance_adjust(9), ["enh_minus"] * 2)
        self.assertEqual(m.enhance_adjust(7), [])
        with self.assertRaises(ValueError):
            m.enhance_adjust(None)

    def test_settings_state(self):
        self.assertEqual(m.settings_state(["金额上限", "1,000,000"])[0], False)
        self.assertEqual(m.settings_state(["装备制作数量", "2000"])[0], True)
        self.assertIsNone(m.settings_state(["别的"])[0])


class FlowTest(unittest.TestCase):
    def test_full_run_with_sword(self):
        game = FakeGame(sword_qty=2000)
        out = run(game)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["reason"], "equip_craft_complete")
        self.assertEqual(out["weapon"], "sword")
        self.assertEqual(out["quantity"], 2000)
        self.assertEqual(out["enhance_value"], 7)
        self.assertTrue(out["enhance_pressed"])
        self.assertEqual(out["steps"][-1], "back_equipment")
        self.assertEqual(game.page, "front")
        # 自动分解 关着 → 必须点一次开关，点完再验证
        self.assertTrue(game.dismantle_on)
        self.assertIn("toggle", game.clicks)

    def test_sword_short_switches_to_staff(self):
        game = FakeGame(sword_qty=465, staff_qty=2000)
        out = run(game)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["weapon"], "staff")
        self.assertEqual(out["quantity"], 2000)
        # 先点铁剑、退回列表、再点法杖
        self.assertLess(game.clicks.index("n_cell_sword"),
                        game.clicks.index("n_cell_staff"))
        self.assertIn("back_detail", game.clicks)

    def test_staff_kept_even_when_also_short(self):
        game = FakeGame(sword_qty=465, staff_qty=900)
        out = run(game)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["weapon"], "staff")
        self.assertEqual(out["quantity"], 900)

    def test_enhance_value_lowered(self):
        game = FakeGame(enhance=9)
        out = run(game)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["enhance_value"], 7)
        self.assertEqual(out["steps"].count("enh_minus"), 2)

    def test_enhance_value_raised(self):
        game = FakeGame(enhance=3)
        out = run(game)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["enhance_value"], 7)
        self.assertEqual(out["steps"].count("enh_plus"), 4)

    def test_autodismantle_already_on(self):
        game = FakeGame(autodismantle=True)
        out = run(game)
        self.assertTrue(out["ok"], out)
        self.assertNotIn("toggle", game.clicks)

    def test_amount_over_cap_stops(self):
        game = FakeGame(amount=1_400_000)
        out = run(game)
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason"], "amount_over_cap")
        self.assertFalse(game.enhanced)
        self.assertIn("cancel", game.clicks)

    def test_wrong_cell_never_spends(self):
        game = FakeGame(sword_title="N 佣兵手杖")   # 点到别的格子
        out = run(game)
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason"], "sword_not_opened")
        self.assertFalse(game.enhanced)
        self.assertNotIn("enhance", game.clicks)

    def test_stop_before_enhance(self):
        game = FakeGame()
        out = run(game, stop_before_enhance=True)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["reason"], "settings_ready")
        self.assertFalse(game.enhanced)
        self.assertNotIn("enhance", game.clicks)
        self.assertEqual(game.page, "settings")

    def test_resume_from_list(self):
        game = FakeGame(start="list")
        out = run(game)
        self.assertTrue(out["ok"], out)
        self.assertTrue(game.enhanced)

    def test_unknown_start_is_refused(self):
        game = FakeGame(start="unknown")
        out = run(game)
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason"], "front_not_confirmed")

    def test_no_input_after_enhance_failure(self):
        game = FakeGame()

        original = game.click

        def click(name):
            original(name)
            if name == "enhance":
                game.page = "unknown"      # 结果弹窗没出来

        game.click = click
        out = run(game)
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason"], "result_not_shown")
        self.assertEqual(game.clicks.count("enhance"), 1)

    def test_scroll_stops_as_soon_as_n_row_visible(self):
        # Case A: N row already visible -> 0 drags
        game0 = FakeGame(start="list")
        game0.find_n_row = lambda: {
            "n_cell_sword": (0.4058, 0.796),
            "n_cell_staff": (0.4715, 0.796),
        }
        out0 = run(game0)
        self.assertTrue(out0["ok"], out0)
        self.assertEqual(out0["steps"].count("drag_up"), 0)

        # Case B: N row appears right after 1 drag -> only 1 drag (not 5)
        game1 = FakeGame(start="list")
        drag_count = {"n": 0}
        orig_drag = game1.drag_up

        def drag_up():
            drag_count["n"] += 1
            orig_drag()

        game1.drag_up = drag_up
        game1.find_n_row = lambda: (
            {"n_cell_sword": (0.4058, 0.796), "n_cell_staff": (0.4715, 0.796)}
            if drag_count["n"] >= 1 else None
        )
        out1 = run(game1)
        self.assertTrue(out1["ok"], out1)
        self.assertEqual(out1["steps"].count("drag_up"), 1)

    def test_detect_n_row_on_synthetic_grid(self):
        from PIL import Image, ImageDraw

        img = Image.new("RGB", (1280, 738), (28, 32, 42))
        d = ImageDraw.Draw(img)
        # Draw 8 evenly spaced green N badges across y=0.78
        for col in range(8):
            bx = int((0.4288 + col * 0.0657) * 1280)
            by = int(0.775 * 738)
            d.rectangle([bx - 5, by - 6, bx + 5, by + 6], fill=(95, 225, 105))
        hit = m.detect_n_row(img)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["badge_count"], 8)
        self.assertAlmostEqual(hit["n_cell_sword"][0], 0.4059, delta=0.005)
        self.assertAlmostEqual(hit["n_cell_staff"][0], 0.4715, delta=0.005)


if __name__ == "__main__":
    unittest.main()
