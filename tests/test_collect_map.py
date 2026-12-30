"""Unit tests for cyclic teleport-map scanning, town/inn disambiguation, and goto logic."""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "mcp_server")))

import collect_map  # noqa: E402
import server  # noqa: E402


def _make_story1_pages(party_on_idx: int = 2) -> list[dict]:
    """Build a realistic Story 1 5-page teleport map (cyclic)."""
    specs = [
        (1, "安全 卢戈镇", "safe"),
        (2, "战斗Ⅰ 卢戈森林", "battle"),
        (3, "战斗Ⅱ 卢戈森林深处", "battle"),
        (4, "安全 卢戈旅馆", "safe"),
        (5, "战斗 野猪洞穴", "battle"),
    ]
    pages = []
    for idx, label, kind in specs:
        markers = [] if idx == party_on_idx else [{"order": 1, "center": {"x": 1100, "y": 700}}]
        pages.append({
            "title": "移动魔法阵",
            "page_index": idx,
            "page_count": len(specs),
            "page_label": label,
            "page_kind": kind,
            "markers": markers,
        })
    return pages


class FakeMapDriver:
    """Simulates a cyclic or bounded teleport-map pager."""

    def __init__(self, pages: list[dict], start_pos: int, cyclic: bool = True):
        self.pages = pages
        self.cursor = start_pos  # 0-based index into self.pages
        self.cyclic = cyclic
        self.turns: list[str] = []

    def current(self, _ctx):
        return dict(self.pages[self.cursor])

    def turn(self, _ctx, _page, direction: str):
        self.turns.append(direction)
        step = 1 if direction == "right" else -1
        nxt = self.cursor + step
        if self.cyclic:
            self.cursor = nxt % len(self.pages)
            return dict(self.pages[self.cursor])
        if 0 <= nxt < len(self.pages):
            self.cursor = nxt
            return dict(self.pages[self.cursor])
        return None


class TestCollectMapCyclic(unittest.TestCase):
    def test_cyclic_scan_from_battle1_selects_town_not_inn(self):
        # Exact 2026-12-29 bug scenario: Story 1 cyclic 5-page map opened on page 2 (战斗Ⅰ).
        pages = _make_story1_pages(party_on_idx=2)
        driver = FakeMapDriver(pages, start_pos=1, cyclic=True)

        with mock.patch.object(collect_map, "_collect_page", side_effect=driver.current), \
             mock.patch.object(collect_map, "_collect_turn_once", side_effect=driver.turn):
            scan = server._collect_scan_pages({})

        self.assertTrue(scan["ok"])
        self.assertTrue(scan["cyclic"])
        self.assertEqual(len(scan["pages"]), 5)
        self.assertEqual(
            [p["page_label"] for p in scan["pages"]],
            ["安全 卢戈镇", "战斗Ⅰ 卢戈森林", "战斗Ⅱ 卢戈森林深处", "安全 卢戈旅馆", "战斗 野猪洞穴"],
        )
        self.assertEqual(scan["town_position"], 1)
        self.assertFalse(scan["opened_leftmost"])
        self.assertEqual(
            [(b["position"], b["page"]["page_label"]) for b in scan["battles"][:2]],
            [(2, "战斗Ⅰ 卢戈森林"), (3, "战斗Ⅱ 卢戈森林深处")],
        )
        # Should stop after exactly one full cycle (5 right turns).
        self.assertEqual(len(driver.turns), 5)

    def test_cyclic_scan_from_town_sets_opened_leftmost_true(self):
        pages = _make_story1_pages(party_on_idx=1)
        driver = FakeMapDriver(pages, start_pos=0, cyclic=True)

        with mock.patch.object(collect_map, "_collect_page", side_effect=driver.current), \
             mock.patch.object(collect_map, "_collect_turn_once", side_effect=driver.turn):
            scan = server._collect_scan_pages({})

        self.assertTrue(scan["ok"])
        self.assertTrue(scan["opened_leftmost"])
        self.assertEqual(scan["town_position"], 1)
        self.assertEqual(scan["pages"][0]["page_label"], "安全 卢戈镇")

    def test_cyclic_scan_from_inn_does_not_treat_inn_as_town(self):
        pages = _make_story1_pages(party_on_idx=4)
        driver = FakeMapDriver(pages, start_pos=3, cyclic=True)

        with mock.patch.object(collect_map, "_collect_page", side_effect=driver.current), \
             mock.patch.object(collect_map, "_collect_turn_once", side_effect=driver.turn):
            scan = server._collect_scan_pages({})

        self.assertTrue(scan["ok"])
        self.assertFalse(scan["opened_leftmost"])
        self.assertEqual(scan["town_position"], 1)
        self.assertEqual(scan["pages"][0]["page_label"], "安全 卢戈镇")

    def test_bounded_non_cyclic_scan_preserves_order(self):
        pages = _make_story1_pages(party_on_idx=3)
        driver = FakeMapDriver(pages, start_pos=2, cyclic=False)

        with mock.patch.object(collect_map, "_collect_page", side_effect=driver.current), \
             mock.patch.object(collect_map, "_collect_turn_once", side_effect=driver.turn):
            scan = server._collect_scan_pages({})

        self.assertTrue(scan["ok"])
        self.assertFalse(scan["cyclic"])
        self.assertEqual(
            [p["page_label"] for p in scan["pages"]],
            ["安全 卢戈镇", "战斗Ⅰ 卢戈森林", "战斗Ⅱ 卢戈森林深处", "安全 卢戈旅馆", "战斗 野猪洞穴"],
        )
        self.assertEqual(scan["town_position"], 1)

    def test_goto_position_uses_shortest_cyclic_path(self):
        # From page 4 (旅馆) to page 1 (卢戈镇) on a 5-page cyclic map:
        # right is 2 steps (4 -> 5 -> 1), left is 3 steps (4 -> 3 -> 2 -> 1).
        pages = _make_story1_pages(party_on_idx=4)
        driver = FakeMapDriver(pages, start_pos=3, cyclic=True)

        with mock.patch.object(collect_map, "_collect_page", side_effect=driver.current), \
             mock.patch.object(collect_map, "_collect_turn_once", side_effect=driver.turn):
            res = server._collect_goto_position(
                {}, 1, target_label="安全 卢戈镇", target_index=1, page_count=5
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["page"]["page_label"], "安全 卢戈镇")
        self.assertEqual(driver.turns, ["right", "right"])

    def test_goto_position_stops_after_one_cycle_when_missing(self):
        pages = _make_story1_pages(party_on_idx=2)
        driver = FakeMapDriver(pages, start_pos=1, cyclic=True)

        with mock.patch.object(collect_map, "_collect_page", side_effect=driver.current), \
             mock.patch.object(collect_map, "_collect_turn_once", side_effect=driver.turn):
            res = server._collect_goto_position(
                {}, 1, target_label="不存在的地图", target_index=1, page_count=5
            )

        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "page_not_reached")
        self.assertLessEqual(len(driver.turns), 5)

    def test_travel_town_refuses_inn_page(self):
        inn_page = _make_story1_pages(party_on_idx=2)[3]
        with mock.patch.object(
            collect_map,
            "_collect_goto_position",
            return_value={"ok": True, "page": inn_page, "position": 1},
        ), mock.patch.object(server, "teleport_map_go_bd2") as mock_go:
            res = server._collect_travel_town({}, 1, target_label="安全 卢戈镇", target_index=1)

        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "town_page_mismatch")
        mock_go.assert_not_called()

    def test_order_scanned_pages_handles_missing_page1_index(self):
        pages = _make_story1_pages(party_on_idx=2)
        # Simulate pill detector failing on page 1 (page_index=0) while starting at page 3.
        pages[0]["page_index"] = 0
        rotated_input = pages[2:] + pages[:2]  # [3, 4, 5, 0(town), 2]
        ordered = server._collect_order_scanned_pages(rotated_input)
        self.assertEqual(ordered[0]["page_label"], "安全 卢戈镇")

    def test_hand_icon_delta_threshold_covers_dark_forest(self):
        self.assertLessEqual(server.TELEPORT_F_DELTA_MIN, 52.1)
        self.assertGreater(server.TELEPORT_F_DELTA_MIN, 15.0)

    def test_collect_search_seconds_ignores_unicode_circled_digits(self):
        from PIL import Image

        img = Image.new("RGB", (200, 200), (0, 0, 0))
        slot = {"center": {"x": 100, "y": 100}, "radius": 40}
        with mock.patch.object(
            server,
            "_cassette_ocr",
            return_value=[{"text": "①", "score": 0.95}, {"text": "142", "score": 0.92}],
        ):
            self.assertEqual(server._collect_search_seconds(img, slot), 142)

    def test_teleport_f_classify_distinguishes_hand_from_shop(self):
        import numpy as np

        # Build two distinct synthetic 48x48 dark-on-bright silhouettes (hand-like vs bag-like).
        hand_tpl = np.full((48, 48), 210, dtype=np.uint8)
        hand_tpl[8:26, 12:16] = 45
        hand_tpl[6:26, 20:24] = 45
        hand_tpl[8:26, 28:32] = 45
        hand_tpl[24:40, 14:34] = 45

        shop_tpl = np.full((48, 48), 210, dtype=np.uint8)
        shop_tpl[10:18, 20:28] = 45
        yy, xx = np.ogrid[:48, :48]
        shop_tpl[((xx - 24) ** 2 + (yy - 30) ** 2) <= 13 ** 2] = 45

        tpls = {"hand": hand_tpl, "shop": shop_tpl}

        # Embed each template into a larger frame and verify classification + brightness invariance.
        for expected_kind, tpl in (("hand", hand_tpl), ("shop", shop_tpl)):
            frame = np.full((240, 240), 120, dtype=np.uint8)
            frame[96:144, 96:144] = np.clip(tpl.astype(np.float32) * 0.75 + 10, 0, 255).astype(np.uint8)
            res = server._teleport_f_classify(
                frame.astype(np.float32), 120.0, 120.0, 48.0 / (2 * server.TELEPORT_F_PATCH_RATIO), templates=tpls
            )
            self.assertEqual(res["classifier"], "template")
            self.assertEqual(res["f_kind"], expected_kind)
            self.assertEqual(res["is_hand"], expected_kind == "hand")

    def test_region_map_classify_safe_normal_battle_and_hunting(self):
        import numpy as np

        h, w = 720, 1280
        # 1. Safe map: green top-left prefix
        safe_rgb = np.full((h, w, 3), 25, dtype=np.uint8)
        safe_rgb[int(h * 0.02):int(h * 0.045), int(w * 0.125):int(w * 0.16)] = (40, 220, 90)
        res_safe = server._region_map_classify(safe_rgb, w, h)
        self.assertEqual(res_safe["kind"], "safe")
        self.assertFalse(res_safe["is_hunting"])

        # 2. Normal battle map: red top-left prefix + grey bottom-left bar
        b_rgb = np.full((h, w, 3), 25, dtype=np.uint8)
        b_rgb[int(h * 0.02):int(h * 0.045), int(w * 0.125):int(w * 0.17)] = (230, 50, 50)
        b_rgb[int(h * 0.90):int(h * 0.95), int(w * 0.16):int(w * 0.28)] = (90, 90, 90)
        res_b = server._region_map_classify(b_rgb, w, h)
        self.assertEqual(res_b["kind"], "battle")
        self.assertFalse(res_b["is_hunting"])

        # 3. Hunting map: red top-left prefix + colorful material icons in bottom-left bar
        hunt_rgb = np.full((h, w, 3), 25, dtype=np.uint8)
        hunt_rgb[int(h * 0.02):int(h * 0.045), int(w * 0.125):int(w * 0.155)] = (230, 50, 50)
        hunt_rgb[int(h * 0.91):int(h * 0.94), int(w * 0.18):int(w * 0.22)] = (230, 160, 20)
        hunt_rgb[int(h * 0.91):int(h * 0.94), int(w * 0.23):int(w * 0.27)] = (220, 40, 40)
        res_h = server._region_map_classify(hunt_rgb, w, h)
        self.assertEqual(res_h["kind"], "battle")
        self.assertTrue(res_h["is_hunting"])

    def test_off_pad_routing_branches(self):
        import numpy as np

        dummy_rgb = np.zeros((100, 100, 3), dtype=np.uint8)
        ctx = {"left": 0, "top": 0, "width": 100, "height": 100}

        # Safe -> M-map autowalk (no slot 5)
        with mock.patch.object(collect_map, "_collect_open_region_map", return_value={"ok": True, "rgb": dummy_rgb}), \
             mock.patch.object(collect_map, "_region_map_classify", return_value={"kind": "safe", "is_hunting": False}), \
             mock.patch.object(collect_map, "_region_map_find_teleport_icons", return_value=[{"x": 40, "y": 50, "score": 0.95}]), \
             mock.patch.object(collect_map, "_collect_autowalk_via_region_map", return_value={"ok": True, "reason": "arrived_on_pad"}) as m_walk, \
             mock.patch.object(server, "cast_teleport_skill_bd2") as m_cast:
            r1 = server._collect_reach_pad_off_circle(ctx, deadline=9999999999.0)
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["route"], "region_map_autowalk")
        m_walk.assert_called_once()
        m_cast.assert_not_called()

        # Hunting battle -> M-map autowalk (combat_triggered propagates cleanly)
        with mock.patch.object(collect_map, "_collect_open_region_map", return_value={"ok": True, "rgb": dummy_rgb}), \
             mock.patch.object(collect_map, "_region_map_classify", return_value={"kind": "battle", "is_hunting": True}), \
             mock.patch.object(collect_map, "_region_map_find_teleport_icons", return_value=[{"x": 40, "y": 50, "score": 0.95}]), \
             mock.patch.object(collect_map, "_collect_autowalk_via_region_map", return_value={"ok": False, "reason": "combat_triggered"}) as m_walk, \
             mock.patch.object(server, "cast_teleport_skill_bd2") as m_cast:
            r2 = server._collect_reach_pad_off_circle(ctx, deadline=9999999999.0)
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["reason"], "combat_triggered")
        m_walk.assert_called_once()
        m_cast.assert_not_called()

        # Normal battle -> close M map & cast slot 5 (no autowalk)
        with mock.patch.object(collect_map, "_collect_open_region_map", return_value={"ok": True, "rgb": dummy_rgb}), \
             mock.patch.object(collect_map, "_region_map_classify", return_value={"kind": "battle", "is_hunting": False}), \
             mock.patch.object(collect_map, "_collect_close_region_map", return_value={"ok": True}) as m_close, \
             mock.patch.object(server, "cast_teleport_skill_bd2", return_value={"ok": True, "reason": "teleport_map_open"}) as m_cast, \
             mock.patch.object(collect_map, "_collect_autowalk_via_region_map") as m_walk:
            r3 = server._collect_reach_pad_off_circle(ctx, deadline=9999999999.0)
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["route"], "teleport_skill_5")
        self.assertTrue(r3["map_open"])
        m_close.assert_called_once()
        m_cast.assert_called_once_with(slot=server.COLLECT_SLOT_TELEPORT)
        m_walk.assert_not_called()

    def test_goto_next_battle_fast_skips_safe_pages_without_ocr(self):
        pages = [
            {"page_index": 1, "page_count": 5, "page_kind": "safe", "markers": []},
            {"page_index": 2, "page_count": 5, "page_kind": "safe", "markers": []},
            {"page_index": 3, "page_count": 5, "page_kind": "battle", "markers": [1]},
        ]
        idx = [0]

        def fake_turn(_ctx, _prev, direction):
            self.assertEqual(direction, "right")
            idx[0] += 1
            return pages[idx[0]]

        with mock.patch.object(collect_map, "_collect_turn_fast", side_effect=fake_turn):
            res = server._collect_goto_next_battle_fast({}, pages[0])
        self.assertTrue(res["ok"])
        self.assertEqual(res["page"]["page_index"], 3)
        self.assertEqual(res["steps"], 2)

    def test_collect_sanitize_strips_footer_sig_and_is_json_serializable(self):
        import json
        import numpy as np

        raw = {
            "ok": False,
            "reason": "safe_page_not_found",
            "page": {
                "page_index": 2,
                "page_kind": "safe",
                "_footer_sig": np.zeros((10, 20, 3), dtype=np.int16),
            },
            "raw_arr": np.ones((4, 4), dtype=np.uint8),
        }
        cleaned = collect_map._collect_sanitize(raw)
        self.assertNotIn("_footer_sig", cleaned["page"])
        # Must serialize cleanly without TypeError on numpy.ndarray.
        encoded = json.dumps(cleaned, ensure_ascii=False)
        self.assertIn("safe_page_not_found", encoded)

    def test_goto_town_fast_handles_story13_pill_misread_and_skips_inn(self):
        # Story 13 scenario: 4 real pages, pill row misreads town as index=2 of 5.
        ctx = {"left": 0, "top": 0, "width": 2560, "height": 1440}
        misread_town = {"page_index": 2, "page_count": 5, "page_kind": "safe", "markers": []}
        with mock.patch.object(collect_map, "_collect_grab", return_value=(None, None)), \
             mock.patch.object(server, "_teleport_map_text", return_value="安全 雪之歌小镇"):
            res = collect_map._collect_goto_town_fast(ctx, misread_town)
        self.assertTrue(res["ok"])
        self.assertEqual(res["steps"], 0)
        self.assertEqual(res["page"]["page_label"], "安全 雪之歌小镇")

        # When opened on an inn (also green safe), it must NOT accept it and must turn to town.
        inn_page = {"page_index": 4, "page_count": 5, "page_kind": "safe", "markers": [1]}
        with mock.patch.object(collect_map, "_collect_grab", return_value=(None, None)), \
             mock.patch.object(server, "_teleport_map_text", side_effect=["安全 旅馆", "安全 雪之歌小镇"]), \
             mock.patch.object(collect_map, "_collect_turn_fast", return_value=misread_town):
            res2 = collect_map._collect_goto_town_fast(ctx, inn_page)
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["steps"], 1)
        self.assertEqual(res2["page"]["page_label"], "安全 雪之歌小镇")

    def test_wait_skills_recovers_from_transient_missing_bar(self):
        seq = [
            {"ok": False, "reason": "skill_bar_not_visible"},
            {"ok": False, "reason": "skill_bar_not_visible"},
            {"ok": True, "skills": [], "selected_group": 2},
        ]
        with mock.patch.object(collect_map, "_collect_skills", side_effect=seq), \
             mock.patch.object(collect_map.time, "sleep", return_value=None):
            res = collect_map._collect_wait_skills({}, timeout=1.0, with_search=False)
        self.assertTrue(res["ok"])


        # Story 9 infirmary (救护站) must also be rejected as non-town safe room.
        self.assertTrue(collect_map._collect_is_inn_label("安全 雷瓦汀基地救护站"))
        self.assertFalse(collect_map._collect_is_inn_label("安全 雷瓦汀基地"))

    def test_collect_gold_ring_detects_story12_broken_ring(self):
        import numpy as np

        h, w = 1440, 2560
        rgb = np.full((h, w, 3), 25, dtype=np.uint8)
        # Draw a broken gold ring (4 disconnected thin arcs around (1157, 690))
        # plus the amber triangle above at y=622..638 — mimicking Story 12 埃克夏城.
        cx, cy = 1157, 690
        yy, xx = np.ogrid[:h, :w]
        rr = np.hypot(xx - cx, yy - cy)
        ang = np.degrees(np.arctan2(yy - cy, xx - cx))
        ring = (rr >= 36) & (rr <= 42)
        broken = ring & (
            ((ang >= -70) & (ang <= -20))
            | ((ang >= 20) & (ang <= 70))
            | ((ang >= 110) & (ang <= 160))
            | ((ang >= -160) & (ang <= -110))
        )
        pointer = (yy >= 622) & (yy <= 638) & (np.abs(xx - cx) <= 8)
        rgb[broken | pointer] = (210, 165, 65)

        ctx = {"left": 0, "top": 0, "width": w, "height": h}
        with mock.patch.object(collect_map, "_collect_grab", return_value=(None, rgb)):
            ring_hit = collect_map._collect_gold_ring(ctx)
        self.assertIsNotNone(ring_hit)
        self.assertAlmostEqual(ring_hit["center"]["x"], cx, delta=4)
        self.assertAlmostEqual(ring_hit["center"]["y"], cy, delta=12)


if __name__ == "__main__":
    unittest.main()
