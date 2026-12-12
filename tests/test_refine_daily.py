"""每日精炼决策层测试；不截图游戏、不加载 OCR、不碰真实素材。"""

import sys
import random
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp_server"))
import refine_daily as m


class FakeGame:
    """最小可用的精炼页面机：只实现 refine_daily 会用到的那几条边。"""

    settle_seconds = 0.0
    result_pause = 0.0

    def __init__(self, *, starred=((0, 0), (3, 0)), repeat_at_mid=2533,
                 target=22, sort_items=("按星级从高到低排序", "按获得时间排序"),
                 scrolled_items=("按魔法抵抗排序", "按自定义标记排序"),
                 refine_result=True, start="front"):
        self.page = start
        self.starred = list(starred)
        self.repeat_at_mid = repeat_at_mid
        self.repeat_value = 1
        self.target_value = target
        self.sort_items = list(sort_items)
        self.scrolled_items = list(scrolled_items)
        self.refine_result = refine_result
        self.clicks = []
        self.point_clicks = []
        self.cell = None
        self.drags = 0
        self.refine_pressed = False
        self.sorted_marked = False
        self.closed_menu = False

    # -- inputs ----------------------------------------------------------
    def click(self, name):
        self.clicks.append(name)
        if name == "bag":
            self.page = "bag"
        elif name == "helmet":
            self.page = "equipment"
        elif name == "sort":
            self.page = "sort"
        elif name == "detail_refine":
            self.page = "refine"
        elif name == "cont_refine":
            self.page = "settings"
        elif name == "dialog_refine":
            self.refine_pressed = True
            self.page = "result" if self.refine_result else "settings"
        elif name == "result_confirm":
            self.page = "refine"
        elif name == "dialog_cancel":
            self.page = "refine"
        elif name == "back":
            self.page = {"refine": "equipment", "equipment": "bag",
                         "bag": "front"}.get(self.page, "front")
        elif name == "detail_back":
            self.page = "equipment"
        elif name == "target_plus":
            self.target_value = min(24, self.target_value + 1)

    def click_point(self, nx, ny):
        self.point_clicks.append((nx, ny))
        if self.page == "sort":
            # 菜单项按 y 命中：点「自定义标记」那一行会把它切成「有…优先」，
            # 点空白（x 不在菜单区）只是把菜单收起，排序保持。
            if nx < 0.70:
                self.page = "equipment"
                return
            for i, text in enumerate(self.sort_items):
                y = 0.2 + i * 0.08
                if abs(ny - y) < 0.04:
                    if "自定义标记" in text:
                        self.sort_items[i] = "有自定义标记优先↑"
                        self.sorted_marked = True
                    break
        elif self.page == "settings":
            self.repeat_value = self.repeat_at_mid

    def close_sort_menu(self):
        self.closed_menu = True
        if self.page == "sort":
            self.page = "equipment"

    def click_cell(self, col, row):
        self.cell = (col, row)
        self.page = "detail"

    def drag_slider(self):
        self.drags += 1
        self.sort_items = list(self.scrolled_items)

    # -- reads -----------------------------------------------------------
    def repeat(self):
        return f"{self.repeat_value}次"

    def target(self):
        return f"{self.target_value}分"

    def observe(self):
        obs = {"page": self.page, "texts": []}
        if self.page in ("equipment", "sort"):
            # 排序菜单是覆盖层，菜单开着时网格照样能读星标（真机实测）。
            obs["starred"] = list(self.starred)
        if self.page == "sort":
            obs["sort_items"] = [
                {"text": text, "x": 0.83, "y": 0.2 + i * 0.08}
                for i, text in enumerate(self.sort_items)
            ]
        if self.page == "settings":
            obs["repeat_text"] = f"{self.repeat_value}次"
            obs["target_text"] = f"{self.target_value}分"
        return obs


def run(game, **kw):
    return m.RefineDailyFlow(game, rng=random.Random(7), **kw).run()


class ClassifyTests(unittest.TestCase):
    def test_pages(self):
        self.assertEqual(m.classify(["精炼装备分数", "1,922,690"]), "refine")
        self.assertEqual(m.classify(["精炼装备分数", "连续精炼", "精炼80", "查看概率"]), "refine")
        self.assertEqual(m.classify(["反复次数", "设置目标分数"]), "settings")
        self.assertEqual(m.classify(["精炼结果", "精炼次数", "确认"]), "result")
        self.assertEqual(m.classify(["设置自定义标记", "穿戴", "精炼"]), "detail")
        self.assertEqual(m.classify(["按自定义标记排序", "按攻击力排序"]), "sort")
        self.assertEqual(m.classify(["比较", "一键强化", "装备420/500"]), "equipment")
        self.assertEqual(m.classify(["道具分类", "消耗品227/250"]), "bag")
        self.assertEqual(m.classify(["我的小屋", "好友", "公会"]), "front")
        self.assertEqual(m.classify(["??"]), "unknown")

    def test_parse_value(self):
        self.assertEqual(m.parse_value("2,533次"), 2533)
        self.assertEqual(m.parse_value("24分"), 24)
        self.assertIsNone(m.parse_value("次"))

    def test_repeat_shift(self):
        self.assertGreater(m.repeat_shift(500), 0)
        self.assertLess(m.repeat_shift(4800), 0)
        self.assertTrue(m.repeat_ok(2000))
        self.assertTrue(m.repeat_ok(3000))
        self.assertFalse(m.repeat_ok(1999))


class FlowTests(unittest.TestCase):
    def test_happy_path(self):
        game = FakeGame()
        out = run(game)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["reason"], "refine_daily_complete")
        self.assertEqual(out["repeat"], 2533)
        self.assertEqual(out["target"], 24)
        self.assertTrue(out["refine_pressed"])
        self.assertEqual(game.page, "front")
        self.assertEqual(game.drags, 1)

    def test_starred_cell_only(self):
        game = FakeGame(starred=[(5, 0)])
        out = run(game)
        self.assertTrue(out["ok"], out)
        self.assertEqual(game.cell, (5, 0))

    def test_marked_sort_already_on_is_left_alone(self):
        # 菜单一打开就写着「有自定义标记优先」时不能再点，点一次会翻成「无」。
        game = FakeGame(sort_items=("按魔法抵抗排序", "有自定义标记优先↑"))
        out = run(game)
        self.assertTrue(out["ok"], out)
        self.assertEqual(game.drags, 0)
        self.assertFalse(
            any(abs(x - 0.83) < 0.01 for x, _y in game.point_clicks),
            game.point_clicks,
        )

    def test_no_star_aborts_without_clicking(self):
        game = FakeGame(starred=[])
        out = run(game)
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason"], "no_starred_item")
        self.assertIsNone(game.cell)
        self.assertFalse(game.refine_pressed)

    def test_repeat_out_of_range_nudges(self):
        game = FakeGame(repeat_at_mid=4800)
        out = run(game)
        # 中点落在 4800，偏移后仍由 fake 固定返回 4800 -> 必须放弃，且不花钱
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason"], "repeat_out_of_range")
        self.assertFalse(game.refine_pressed)

    def test_stop_before_refine(self):
        game = FakeGame()
        out = run(game, stop_before_refine=True)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["reason"], "settings_ready")
        self.assertFalse(game.refine_pressed)
        self.assertEqual(out["target"], 24)

    def test_result_missing_reports(self):
        game = FakeGame(refine_result=False)
        out = run(game)
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason"], "result_not_shown")


if __name__ == "__main__":
    unittest.main()
