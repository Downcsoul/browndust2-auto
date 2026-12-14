"""Offline unit tests for fast_vision, dual_system and screen_ops fast-slow upgrades.

Runs completely offline with synthetic images; requires no running game window
and no game assets.
"""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp_server"))

import dual_system
import fast_vision
import screen_ops


def _make_ui_frame(size=(1280, 738), *, draw_x_at=(960, 200), draw_second_x=None) -> Image.Image:
    """Create a synthetic dark UI frame with a crisp close 'X' icon."""
    img = Image.new("RGB", size, (32, 36, 46))
    draw = ImageDraw.Draw(img)
    # Draw a modal panel
    w, h = size
    draw.rectangle([int(w * 0.2), int(h * 0.2), int(w * 0.8), int(h * 0.8)], fill=(48, 54, 68), outline=(110, 120, 140), width=2)

    def draw_close_button(cx: int, cy: int, r: int = 18):
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(24, 24, 28), outline=(240, 240, 245), width=3)
        draw.line([(cx - 9, cy - 9), (cx + 9, cy + 9)], fill=(250, 250, 250), width=3)
        draw.line([(cx - 9, cy + 9), (cx + 9, cy - 9)], fill=(250, 250, 250), width=3)

    if draw_x_at is not None:
        draw_close_button(*draw_x_at)
    if draw_second_x is not None:
        draw_close_button(*draw_second_x)
    return img


class TemplateStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.stats = fast_vision.PerfStats()
        self.store = fast_vision.TemplateStore(self.tmp.name, stats=self.stats)

    def tearDown(self):
        self.tmp.cleanup()

    def test_save_match_and_multiscale(self):
        frame_hi = _make_ui_frame((2560, 1476), draw_x_at=(1920, 400))
        saved = self.store.save_from_frame(
            "promo_close_x",
            frame_hi,
            cx=1920,
            cy=400,
            box_w=64,
            box_h=64,
            search_roi=[0.5, 0.1, 0.45, 0.4],
            note="synthetic close button",
        )
        self.assertTrue(saved["ok"])
        self.assertEqual(len(self.store.list_templates()), 1)

        # Match on same resolution when X drifted slightly left
        frame_drifted = _make_ui_frame((2560, 1476), draw_x_at=(1760, 384))
        res = self.store.match("promo_close_x", frame_drifted, threshold=0.85)
        self.assertTrue(res["matched"], res)
        self.assertAlmostEqual(res["cx"], 1760, delta=3)
        self.assertAlmostEqual(res["cy"], 384, delta=3)

        # Match on resized 1536x864 client (multi-scale check)
        frame_lo = frame_drifted.resize((1536, 864), Image.LANCZOS)
        res_lo = self.store.match("promo_close_x", frame_lo, threshold=0.80)
        self.assertTrue(res_lo["matched"], res_lo)
        self.assertAlmostEqual(res_lo["rx"], 1760 / 2560, delta=0.01)
        self.assertAlmostEqual(res_lo["ry"], 384 / 1476, delta=0.01)

    def test_reject_ambiguous_duplicate_icons(self):
        frame_one = _make_ui_frame((1280, 738), draw_x_at=(960, 200))
        self.store.save_from_frame("close_btn", frame_one, cx=960, cy=200, box_w=48, box_h=48)

        frame_two = _make_ui_frame((1280, 738), draw_x_at=(960, 200), draw_second_x=(760, 200))
        res = self.store.match("close_btn", frame_two, threshold=0.85, reject_ambiguous=True)
        self.assertFalse(res["matched"])
        self.assertEqual(res["reason"], "ambiguous_match")

    def test_delete_and_invalid_name(self):
        with self.assertRaises(ValueError):
            fast_vision.validate_template_name("../escape")
        frame = _make_ui_frame()
        self.store.save_from_frame("temp_icon", frame, cx=960, cy=200)
        self.assertTrue(self.store.delete("temp_icon"))
        self.assertEqual(len(self.store.list_templates()), 0)
        res = self.store.match("temp_icon", frame)
        self.assertFalse(res["matched"])
        self.assertEqual(res["reason"], "template_not_found")


class DualSystemTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.stats = fast_vision.PerfStats()
        self.store = fast_vision.TemplateStore(self.tmp.name, stats=self.stats)

    def tearDown(self):
        self.tmp.cleanup()

    def test_vlm_inspection_marks_and_downscale_coordinates(self):
        frame = _make_ui_frame((2560, 1476), draw_x_at=(1920, 400))

        def fake_ocr(_crop, origin=(0, 0), **_kw):
            # crop is downscaled to 1280x738 (0.5x); boxes map back to 2560x1476 client pixels
            ox, oy = origin
            return [
                {
                    "text": "公告",
                    "raw": "公告",
                    "score": 0.99,
                    "x": ox + 600.0,
                    "y": oy + 160.0,
                    "x2": ox + 660.0,
                    "y2": oy + 185.0,
                    "cx": ox + 630.0,
                    "cy": oy + 172.5,
                }
            ]

        bundle = dual_system.build_vlm_inspection(
            frame,
            max_width=1280,
            draw_grid=True,
            include_ocr=True,
            include_icons=True,
            ocr_fn=fake_ocr,
            image_format="jpeg",
        )
        self.assertEqual(bundle["format"], "jpeg")
        self.assertEqual(bundle["preview_size"]["width"], 1280)
        self.assertEqual(bundle["client_size"], {"width": 2560, "height": 1476})
        # Verify JPEG decodes cleanly
        decoded = Image.open(io.BytesIO(bundle["image_bytes"]))
        self.assertEqual(decoded.size, (1280, 738))

        ocr_marks = [m for m in bundle["marks"] if m["kind"] == "ocr"]
        icon_marks = [m for m in bundle["marks"] if m["kind"] == "icon"]
        self.assertEqual(len(ocr_marks), 1)
        self.assertEqual(ocr_marks[0]["cx"], 1260.0)
        # Icon detector should find the synthetic close button near (1920, 400)
        self.assertTrue(
            any(abs(m["cx"] - 1920) < 15 and abs(m["cy"] - 400) < 15 for m in icon_marks),
            icon_marks,
        )

    def test_fast_slow_routing_tiers(self):
        frame = _make_ui_frame((1280, 738), draw_x_at=(960, 200))
        self.store.save_from_frame("promo_x", frame, cx=960, cy=200, box_w=48, box_h=48)

        ocr_calls = []

        def fake_ocr(_crop, origin=(0, 0), rec_only=False, **_kw):
            ocr_calls.append(rec_only)
            return [
                {
                    "text": "确认",
                    "raw": "确认",
                    "score": 0.98,
                    "x": 600,
                    "y": 500,
                    "x2": 680,
                    "y2": 540,
                    "cx": 640,
                    "cy": 520,
                }
            ]

        # Tier 1: template hits without invoking OCR
        r1 = dual_system.resolve_target_fast_slow(
            frame,
            template_store=self.store,
            ocr_fn=fake_ocr,
            template="promo_x",
            texts=["确认"],
            stats=self.stats,
        )
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["system"], "system1_template")
        self.assertEqual(len(ocr_calls), 0)

        # Tier 2: missing template falls back to fast OCR (rec_only propagated)
        r2 = dual_system.resolve_target_fast_slow(
            frame,
            template_store=self.store,
            ocr_fn=fake_ocr,
            template="missing_tmpl",
            texts=["确认"],
            rec_only=True,
            stats=self.stats,
        )
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["system"], "system1_ocr")
        self.assertEqual(ocr_calls, [True])
        self.assertEqual(r2["point"], {"x": 640, "y": 520})

        # Tier 3: neither hits -> escalate cleanly to System 2
        r3 = dual_system.resolve_target_fast_slow(
            frame,
            template_store=self.store,
            ocr_fn=fake_ocr,
            template="missing_tmpl",
            texts=["不存在的按钮"],
            stats=self.stats,
        )
        self.assertFalse(r3["ok"])
        self.assertTrue(r3["needs_system2"])
        self.assertEqual(r3["system"], "system2_required")
        self.assertEqual(self.stats.system2_escalations, 1)


class ScreenOpsUpgradesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = fast_vision.TemplateStore(self.tmp.name, stats=None)

    def tearDown(self):
        self.tmp.cleanup()

    def test_template_match_condition(self):
        frame_hit = _make_ui_frame((640, 369), draw_x_at=(480, 100))
        frame_miss = _make_ui_frame((640, 369), draw_x_at=None)
        self.store.save_from_frame("x_btn", frame_hit, cx=480, cy=100, box_w=44, box_h=44)

        hit = screen_ops.evaluate_condition(
            {"kind": "template_match", "name": "x_btn", "threshold": 0.85},
            frame=frame_hit,
            baseline=frame_hit,
            previous=frame_hit,
            ocr_fn=lambda *_a, **_k: [],
            width=640,
            height=369,
            template_fn=self.store.match,
        )
        self.assertTrue(hit["matched"], hit)

        miss = screen_ops.evaluate_condition(
            {"kind": "template_not_match", "name": "x_btn", "threshold": 0.85},
            frame=frame_miss,
            baseline=frame_hit,
            previous=frame_hit,
            ocr_fn=lambda *_a, **_k: [],
            width=640,
            height=369,
            template_fn=self.store.match,
        )
        self.assertTrue(miss["matched"], miss)

    def test_skip_unchanged_ocr_during_wait_but_not_stable_or_guard(self):
        same_frame = _make_ui_frame((640, 369), draw_x_at=(480, 100))
        changed_frame = _make_ui_frame((640, 369), draw_x_at=(180, 260))
        frames = [same_frame, same_frame, same_frame, changed_frame]
        idx = {"i": 0}
        ocr_calls = {"n": 0}
        skips = {"n": 0}

        def grab():
            f = frames[min(idx["i"], len(frames) - 1)]
            idx["i"] += 1
            return f

        def fake_ocr(crop, **_kw):
            ocr_calls["n"] += 1
            # Return match only once the changed frame arrives
            if crop.getpixel((180, 260)) != same_frame.getpixel((180, 260)):
                return [{"text": "完成", "raw": "完成", "score": 0.99, "x": 10, "y": 10, "x2": 50, "y2": 30, "cx": 30, "cy": 20}]
            return []

        ev = screen_ops.Evaluator(
            grab=grab,
            ocr_fn=fake_ocr,
            width=640,
            height=369,
            baseline=same_frame,
            skip_unchanged_ocr=True,
            on_ocr_skip=lambda: skips.__setitem__("n", skips["n"] + 1),
        )
        now_t = {"t": 0.0}

        def fake_sleep(dt):
            now_t["t"] += dt

        res = screen_ops.run_wait_for_screen(
            ev=ev,
            condition={"kind": "ocr_contains", "text": "完成"},
            timeout=5.0,
            poll=0.2,
            sleep=fake_sleep,
            now=lambda: now_t["t"],
        )
        self.assertTrue(res["ok"])
        # 4 frames read: 1st OCR ran, 2nd & 3rd identical frames skipped OCR, 4th changed frame ran OCR
        self.assertEqual(ocr_calls["n"], 2)
        self.assertEqual(skips["n"], 2)

        # wait_until_stable must force fresh OCR on every hit
        fresh_calls = {"n": 0}

        def always_hit(_crop, **_kw):
            fresh_calls["n"] += 1
            return [{"text": "稳态", "raw": "稳态", "score": 0.99, "x": 10, "y": 10, "x2": 50, "y2": 30, "cx": 30, "cy": 20}]

        ev2 = screen_ops.Evaluator(
            grab=lambda: same_frame,
            ocr_fn=always_hit,
            width=640,
            height=369,
            baseline=same_frame,
            skip_unchanged_ocr=True,
        )
        res_stable = screen_ops.run_wait_until_stable(
            ev=ev2,
            condition={"kind": "ocr_contains", "text": "稳态"},
            hits=2,
            timeout=5.0,
            poll=0.1,
            sleep=lambda _dt: None,
            now=lambda: 0.0,
        )
        self.assertTrue(res_stable["ok"])
        self.assertEqual(fresh_calls["n"], 2)


class ServerRegressionTests(unittest.TestCase):
    def test_inspect_bd2_for_vlm_fastmcp_serialization(self):
        import asyncio
        from unittest import mock
        import server

        frame = _make_ui_frame((640, 369), draw_x_at=(480, 100))
        tool = server.mcp._tool_manager.get_tool("inspect_bd2_for_vlm")
        self.assertIsNotNone(tool)
        self.assertIsNone(tool.output_schema)

        with (
            mock.patch.object(
                server,
                "_screen_open",
                return_value={"left": 0, "top": 0, "width": 640, "height": 369},
            ),
            mock.patch.object(server, "_screen_grab", return_value=frame),
        ):
            converted = asyncio.run(
                tool.run(
                    {"include_ocr": False, "include_icons": True, "draw_grid": True},
                    convert_result=True,
                )
            )
        self.assertIsInstance(converted, list)
        self.assertEqual(len(converted), 2)
        self.assertEqual(type(converted[0]).__name__, "ImageContent")
        self.assertEqual(type(converted[1]).__name__, "TextContent")
        self.assertIn('"system2_vlm"', converted[1].text)

    def test_skill_find_anchor_ignores_sunlit_desert_sand_and_uses_client_scale(self):
        import cv2
        import numpy as np
        import server

        width, height = 2560, 1476
        # Fill lower-right with sunlit desert sand (H=18, S=145, V=235)
        hsv = np.zeros((height, width, 3), dtype=np.uint8)
        hsv[int(height * 0.55) :, int(width * 0.60) :] = (18, 145, 235)
        # Add a bright distractor blob near the SPACE button (outside group strip)
        cv2.circle(hsv, (2188, 1336), 36, (23, 190, 210), -1)
        # Draw the real opaque gold group-2 button (H=23, S=190, V=208, r=33)
        cv2.circle(hsv, (2327, 1384), 33, (23, 190, 208), -1)
        rgb = cv2.cvtColor(hsv, cv2.COLOR_HSV2RGB)

        anchor = server._skill_find_anchor(rgb, width, height)
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor["selected_group"], 2)
        self.assertAlmostEqual(anchor["x"], 2327.0, delta=2.0)
        self.assertAlmostEqual(anchor["y"], 1384.0, delta=2.0)
        self.assertAlmostEqual(anchor["scale"], width / server.SKILL_REF_W, places=4)


if __name__ == "__main__":
    unittest.main()
