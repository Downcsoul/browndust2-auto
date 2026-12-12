"""PIL 内存图像与注入回调测试；不截图游戏、不加载 OCR、不读写测试素材。"""

import copy
from pathlib import Path
import sys
import unittest

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp_server"))
import daily_game_io as m


def box(text, x=.40, y=.40):
    return dict(text=text, score=.99, x=round(x * 1000), y=round(y * 1000),
                x2=round((x + .12) * 1000), y2=round((y + .025) * 1000))


def home():
    # 全部落在已验证的顶部 0..0.22h 标签带；「我的小屋」图标在其标签上方。
    # 「抽抽乐」只是入口动作的 OCR 目标，不参与页面身份判定。
    return [box(text, .05, y) for text, y in
            zip(m.HOME_KEYS, (.14, .03, .06, .10, .18))] + [box("抽抽乐", .05, .90)]


def room():
    return [box("我的小屋", .15, .03), box("调整布局", .45, .10), box("预设", .65, .10)]


def pool(name="服装抽抽乐"):
    return [box(name, .15, .03), box("查看概率", .65, .70), box("抽抽乐记录", .65, .80),
            box("装备", .05, .30), box(m.protocol.FREE, .40, .90)]


def dialog(name="服装", count="2"):
    return [box("目前有" + count + "次免费" + name + "抽抽乐可以抽取", .30, .30),
            box("是否全部进行？", .40, .45), box("免费" + count + "次", .55, .60),
            box("确认", .60, .70)]


def ticket():
    return [box(t, .40, y) for t, y in zip(
        ("抽抽乐券", "可免费抽1次的抽抽乐券", "查看获取途径"), (.30, .45, .60))]


class Fake:
    def __init__(self, boxes=None):
        self.image = Image.new("RGB", (1000, 1000), (190, 190, 190))
        self.identity = (123, 11, 22, 1000, 1000, 456)
        self.foreground = True
        self.boxes = home() if boxes is None else boxes
        self.now = 100.
        self.snapshots = 0
        self.ocrs = 0
        self.clicks = []
        self.on_snapshot = None
        self.ocr_delay = 0
        self.click_error = False
        self.io = m.GameIO(self.snapshot, self.ocr, self.click, self.clock, self.pause)

    def clock(self):
        return self.now

    def pause(self, seconds):
        raise AssertionError("门禁不应暂停")

    def snapshot(self):
        self.snapshots += 1
        if self.on_snapshot:
            self.on_snapshot(self)
        return self.image, self.identity, self.foreground

    def ocr(self, image):
        self.ocrs += 1
        self.now += self.ocr_delay
        if isinstance(self.boxes, Exception):
            raise self.boxes
        return copy.deepcopy(self.boxes)

    def click(self, x, y):
        self.clicks.append((x, y))
        if self.click_error:
            raise RuntimeError("模拟输入异常")

    def action(self, frame, name="enter_house", point=None, pool=None):
        if point is None:
            target = self.io._target(frame, name, pool)
            point = target[0] if target else (.5, .5)
        return dict(kind="click", name=name, point=point, pool=pool,
                    consuming=name == "submit_free", deadline=130., evidence={
                        "frame_id": frame.frame_id, "captured_at": frame.captured_at,
                        "window": frame.window, "foreground": frame.foreground,
                        "full_ocr": frame.full_ocr, "overlay": frame.overlay,
                        "scene": m.protocol._scene(frame), "valid_until": 120.,
                        "boxes": [dict(text=b.text, score=b.score, rect=b.rect) for b in frame.boxes]})


class GameIOTests(unittest.TestCase):
    def rejected(self, fake, action, reason=None):
        receipt = fake.io.act(action)
        self.assertIs(receipt["guarded"], True)
        self.assertIs(receipt["performed"], False)
        self.assertIn("frame_id", receipt)
        if reason:
            self.assertEqual(receipt["reason"], reason)
        self.assertEqual(fake.clicks, [])
        return receipt

    def test_fresh_observation_and_single_injected_ocr(self):
        f = Fake()
        a, b = f.io.observe(), f.io()
        self.assertNotEqual(a.frame_id, b.frame_id)
        # 每次 observe：1 张供 OCR + 1 张 OCR 后的输入门禁基准帧。
        self.assertEqual((f.snapshots, f.ocrs), (4, 2))
        self.assertTrue(b.full_ocr)
        self.assertEqual(b.window, f.identity[:5])
        self.assertIn("bright", b.layout)
        self.assertEqual(m.protocol._scene(b), "home")

    def test_bottom_navigation_alone_is_not_front_page(self):
        bottom = [box("任务", .05, .50), box("成就", .05, .60),
                  box("商店", .05, .70), box("抽抽乐", .05, .90)]
        f = Fake(bottom)
        frame = f.io.observe()
        self.assertEqual(frame.overlay, "unknown")
        self.assertNotEqual(m.protocol._scene(frame), "home")

        f = Fake(bottom + [box("我的小屋", .05, .14)])
        self.assertEqual(f.io.observe().overlay, "unknown")

    def test_other_page_markers_block_front_identity(self):
        for marker in ("公会商店", "格鲁菲餐厅", "累计奖励"):
            with self.subTest(marker=marker):
                f = Fake(home() + [box(marker, .60, .50)])
                frame = f.io.observe()
                self.assertNotIn("home", frame.layout)
                self.assertNotEqual(m.protocol._scene(frame), "home")

    def test_room_wins_over_background_front_labels(self):
        # 小屋页可能透出前台顶部标签；不能让两个候选把页面变成 unknown。
        f = Fake(room() + [box("好友", .05, .14), box("公会", .05, .06)])
        frame = f.io.observe()
        self.assertIn("room", frame.layout)
        self.assertEqual(m.protocol._scene(frame), "room")

    def test_house_icon_uses_verified_label_offset(self):
        f = Fake(home())
        frame = f.io.observe()
        label = m.protocol._one(frame, "我的小屋", m.protocol._top)
        icon = m.protocol.house_icon(frame)
        self.assertIsNotNone(label)
        self.assertIsNotNone(icon)
        self.assertAlmostEqual(icon[0], label.point[0])
        self.assertAlmostEqual(icon[1], label.point[1] - m.protocol.FRONT_ICON_DY)

    def test_normal_and_customer_pixel_coordinates(self):
        f = Fake()
        frame = f.io.observe()
        receipt = f.io.act(f.action(frame))
        self.assertTrue(receipt["performed"])
        self.assertEqual(receipt["frame_id"], frame.frame_id)
        # 顶部「我的小屋」标签中心 y≈0.1525，图标中心 = y − 0.043h。
        self.assertEqual(f.clicks, [(110, 109)])
        # observe 两张 + act 两次门禁截图。
        self.assertEqual((f.snapshots, f.ocrs), (4, 1))

    def test_all_authorized_navigation_targets(self):
        cases = [(home(), "enter_gacha", None), (room(), "leave_house", None),
                 (pool(), "equipment_tab", None), (pool(), "leave_gacha", None),
                 (pool(), "open_free", "服装抽抽乐"), (ticket(), "close_ticket", None),
                 (dialog(), "submit_free", "服装抽抽乐")]
        for boxes, name, pool_name in cases:
            with self.subTest(name=name):
                f = Fake(boxes)
                frame = f.io.observe()
                self.assertTrue(f.io.act(f.action(frame, name, pool=pool_name))["performed"])
                if name in ("leave_house", "leave_gacha"):
                    self.assertEqual(f.clicks, [(90, 44)])
                if name == "close_ticket":
                    self.assertEqual(f.clicks, [(739, 306)])

    def test_empty_success_and_failed_ocr_distinct(self):
        for boxes, full in (([], True), (RuntimeError("OCR"), False), ([{"text": "坏框"}], False)):
            f = Fake(boxes)
            frame = f.io.observe()
            self.assertIs(frame.full_ocr, full)
            self.assertEqual(frame.overlay, "unknown")
            self.rejected(f, f.action(frame))

    def test_deadline_before_snapshot(self):
        f = Fake()
        with self.assertRaises(TimeoutError):
            f.io.observe(deadline=100.)
        self.assertEqual((f.snapshots, f.ocrs), (0, 0))

    def test_deadline_after_snapshot_before_ocr(self):
        f = Fake()
        f.on_snapshot = lambda fake: setattr(fake, "now", 102.)
        with self.assertRaises(TimeoutError):
            f.io.observe(deadline=101.)
        self.assertEqual(f.ocrs, 0)

    def test_synchronous_ocr_deadline_checked_after_completion(self):
        f = Fake()
        f.ocr_delay = 3
        with self.assertRaises(TimeoutError):
            f.io.observe(deadline=102.)
        self.assertEqual(f.ocrs, 1)
        self.assertIsNone(f.io._cached)

    def test_expiry_future_and_extended_validity(self):
        for now, until in ((120., 120.), (121., 120.), (99., 120.), (100., 121.)):
            f = Fake()
            action = f.action(f.io.observe())
            f.now = now
            action["evidence"]["valid_until"] = until
            self.rejected(f, action)

    def test_action_deadline_during_last_snapshot(self):
        f = Fake()
        action = f.action(f.io.observe())
        f.on_snapshot = lambda fake: setattr(fake, "now", 131.) if fake.snapshots == 3 else None
        self.rejected(f, action, "deadline")

    def test_identity_hwnd_pid_geometry_and_position(self):
        for index in range(6):
            f = Fake()
            action = f.action(f.io.observe())
            identity = list(f.identity)
            identity[index] += 1
            f.identity = tuple(identity)
            self.rejected(f, action)

    def test_identity_checked_again_immediately_before_click(self):
        f = Fake()
        action = f.action(f.io.observe())
        def change(fake):
            if fake.snapshots == 3:
                fake.identity = (*fake.identity[:5], 999)
        f.on_snapshot = change
        self.rejected(f, action, "identity_changed")
        self.assertEqual(f.snapshots, 3)

    def test_foreground_observation_and_both_guard_frames(self):
        # 快照序号：observe 1(OCR 前)/2(补截基准)，act 两次门禁用 3/4。
        for at in (1, 3, 4):
            f = Fake()
            def change(fake, at=at):
                fake.foreground = fake.snapshots != at
            f.on_snapshot = change
            self.rejected(f, f.action(f.io.observe()))
        # 补截基准帧自身失焦：observe 必须 fail closed，不留下可用证据。
        f = Fake()
        def lose_gate(fake):
            fake.foreground = fake.snapshots != 2
        f.on_snapshot = lose_gate
        with self.assertRaises(ValueError):
            f.io.observe()
        self.assertIsNone(f.io._cached)

    def test_target_and_ocr_box_changes_are_rejected(self):
        # 点击点邻域或任一页面身份文字框内部变化，都必须拒绝输入。
        for rect in ((60, 80, 170, 140),           # 点击点邻域
                     (50, 140, 170, 165)):         # 「我的小屋」文字框内部
            f = Fake()
            action = f.action(f.io.observe())
            ImageDraw.Draw(f.image).rectangle(rect, fill="black")
            self.rejected(f, action, "image_changed")

    def test_rotating_background_illustration_is_allowed(self):
        # 真机 2026-12-01：前台立绘轮播只改背景，UI 文字框内部稳定
        # （框内 mean 0.36–2.52，背景区域 mean 49.9–112.2）。
        # 大片背景变化不应被误判成页面切换。
        f = Fake()
        action = f.action(f.io.observe())
        for rect in ((0, 250, 800, 700), (0, 700, 1000, 880)):
            ImageDraw.Draw(f.image).rectangle(rect, fill="black")
        self.assertTrue(f.io.act(action)["performed"])

    def test_last_guard_frame_image_change(self):
        f = Fake()
        action = f.action(f.io.observe())
        def change(fake):
            if fake.snapshots == 4:
                # 最后一次门禁截图时页面身份文字框内部发生变化。
                ImageDraw.Draw(fake.image).rectangle((50, 140, 170, 165), fill="black")
        f.on_snapshot = change
        self.rejected(f, action, "image_changed")

    def test_small_background_animation_allowed(self):
        f = Fake()
        action = f.action(f.io.observe())
        f.image = Image.new("RGB", (1000, 1000), (193, 193, 193))
        ImageDraw.Draw(f.image).rectangle((900, 800, 999, 999), fill="black")
        self.assertTrue(f.io.act(action)["performed"])

    def test_no_brightness_from_global_background_or_white_text(self):
        f = Fake()
        ImageDraw.Draw(f.image).rectangle((0, 100, 260, 999), fill=(45, 45, 45))
        for b in f.boxes:
            ImageDraw.Draw(f.image).rectangle((b["x"], b["y"], b["x2"], b["y2"]), fill="white")
        frame = f.io.observe()
        self.assertNotIn("bright", frame.layout)
        self.assertEqual(frame.overlay, "unknown")

    def test_front_brightness_gate_uses_verified_lower_thresholds(self):
        boxes = [m.protocol.Box(t, .99, rect) for t, rect in (
            ("我的小屋", (.05, .14, .15, .17)),
            ("好友", (.25, .14, .35, .17)),
            ("公会", (.45, .14, .55, .17)))]
        for level, expected in ((190, True), (130, True), (80, False)):
            with self.subTest(level=level):
                image = Image.new("RGB", (1000, 1000), (level,) * 3)
                self.assertIs(m._front_bright(image, boxes), expected)
        # room / pool 的阈值不放宽；少于两个标签也不给过。
        self.assertFalse(m._bright(Image.new("RGB", (1000, 1000), (100,) * 3), boxes))
        self.assertFalse(m._front_bright(
            Image.new("RGB", (1000, 1000), (190,) * 3), boxes[:1]))

    def test_front_tolerates_one_dark_icon_but_rejects_black_frame(self):
        boxes = [m.protocol.Box(t, .99, rect) for t, rect in (
            ("我的小屋", (.05, .14, .15, .17)),
            ("好友", (.25, .14, .35, .17)),
            ("公会", (.45, .14, .55, .17)))]
        image = Image.new("RGB", (1000, 1000), (190,) * 3)
        x, y, x2, y2 = m._pixels(boxes[0].rect, image.size)
        ImageDraw.Draw(image).rectangle((x - 30, y - 30, x2 + 30, y2 + 30),
                                        fill=(20, 20, 20))
        self.assertTrue(m._front_bright(image, boxes))   # 局部特效不否决整页
        ImageDraw.Draw(image).rectangle((300, 300, 700, 700), fill=(0, 0, 0))
        self.assertFalse(m._front_bright(image, boxes))  # 整屏黑帧必须拒绝

    def test_room_and_pool_need_complete_bright_layout(self):
        for boxes in ([room()[0]], room()[:2], pool()[:2]):
            f = Fake(boxes)
            self.assertEqual(f.io.observe().overlay, "unknown")
        for boxes in (room(), pool()):
            f = Fake(boxes)
            f.image.paste((40, 40, 40), (0, 0, 1000, 1000))
            self.assertEqual(f.io.observe().overlay, "unknown")

    def test_dark_room_title_does_not_veto_verified_room(self):
        # 真机 2026-12-01 小屋页：标题压在深色顶栏（54.16/0.06），
        # 其余按钮 155–218/0.67–1.0，中央 94.06；多数决应放行。
        f = Fake(room())
        title = room()[0]
        ImageDraw.Draw(f.image).rectangle(
            (title["x"] - 15, title["y"] - 15,
             title["x2"] + 15, title["y2"] + 15), fill=(25, 25, 25))
        frame = f.io.observe()
        self.assertEqual(frame.overlay, "none")
        self.assertIn("room", frame.layout)

    def test_unknown_animation_and_result_have_no_controls(self):
        for boxes, name in (([box("跳过", .8, .05)], "skip"),
                             ([box("抽抽乐结果")], "leave_result")):
            f = Fake(boxes)
            frame = f.io.observe()
            self.assertEqual(frame.overlay, "unknown")
            self.assertEqual(frame.controls, ())
            self.rejected(f, f.action(frame, name))

    def test_point_tampering_and_invalid_values(self):
        for point in ((.5, .5), (-.1, .5), (1., .5), (float("nan"), .5), (True, .5), (0,)):
            f = Fake()
            self.rejected(f, f.action(f.io.observe(), point=point))

    def test_evidence_forgery(self):
        changes = {"frame_id": "伪造", "window": (123, 0, 0, 1000, 1000),
                   "captured_at": 101., "foreground": False, "full_ocr": False,
                   "overlay": "dialog", "scene": "room", "boxes": []}
        for key, value in changes.items():
            f = Fake()
            action = f.action(f.io.observe())
            action["evidence"][key] = value
            self.rejected(f, action)

    def test_cached_evidence_required_not_reusable_or_cross_instance(self):
        f = Fake()
        action = f.action(f.io.observe())
        self.rejected(Fake(), action)
        f.io.observe()
        self.rejected(f, action)
        action = f.action(f.io.observe())
        self.assertTrue(f.io.act(action)["performed"])
        self.assertFalse(f.io.act(action)["performed"])
        self.assertEqual(len(f.clicks), 1)

    def test_unknown_action_kind_and_consuming_flags(self):
        for key, value in (("name", "purchase"), ("kind", "drag"), ("consuming", True)):
            f = Fake()
            action = f.action(f.io.observe())
            action[key] = value
            self.rejected(f, action)

    def test_submit_requires_dialog_matching_free_count_and_pool(self):
        cases = [(dialog(), "装备抽抽乐"), (pool(), "服装抽抽乐"),
                 (dialog()[:-2] + [box("免费3次", .55, .60)], "服装抽抽乐"),
                 (dialog() + [box("装备抽抽乐", .15, .03)], "服装抽抽乐"),
                 (dialog() + [box("消耗钻石", .4, .5)], "服装抽抽乐")]
        for boxes, name in cases:
            f = Fake(boxes)
            self.rejected(f, f.action(f.io.observe(), "submit_free", pool=name))

    def test_submit_equipment_free_button_without_confirm(self):
        f = Fake(dialog("装备")[:-1])
        frame = f.io.observe()
        self.assertEqual(frame.overlay, "dialog")
        self.assertTrue(f.io.act(f.action(frame, "submit_free", pool="装备抽抽乐"))["performed"])

    def test_consuming_flag_cannot_be_omitted(self):
        f = Fake(dialog())
        action = f.action(f.io.observe(), "submit_free", pool="服装抽抽乐")
        del action["consuming"]
        self.rejected(f, action)

    def test_click_exception_never_reports_success_or_retries(self):
        f = Fake(dialog())
        action = f.action(f.io.observe(), "submit_free", pool="服装抽抽乐")
        f.click_error = True
        receipt = f.io.act(action)
        self.assertFalse(receipt["performed"])
        self.assertEqual(receipt["reason"], "click_error_result_unknown")
        self.assertFalse(f.io.act(action)["performed"])
        self.assertEqual(len(f.clicks), 1)

    def test_non_square_client_coordinates_ignore_screen_offset(self):
        f = Fake(room())
        f.image = Image.new("RGB", (1920, 1080), (190, 190, 190))
        f.identity = (123, -200, 70, 1920, 1080, 456)
        for b in f.boxes:
            for key in ("x", "x2"):
                b[key] *= 1.92
            for key in ("y", "y2"):
                b[key] *= 1.08
        frame = f.io.observe()
        self.assertTrue(f.io.act(f.action(frame, "leave_house"))["performed"])
        self.assertEqual(f.clicks, [(173, 48)])

    def test_expiry_during_final_snapshot(self):
        f = Fake()
        action = f.action(f.io.observe())
        f.on_snapshot = lambda fake: setattr(fake, "now", 120.) if fake.snapshots == 3 else None
        self.rejected(f, action, "deadline")

    def test_click_false_not_success(self):
        f = Fake()
        action = f.action(f.io.observe())
        f.io.click = lambda x, y: False
        receipt = f.io.act(action)
        self.assertFalse(receipt["performed"])
        self.assertEqual(receipt["reason"], "click_error_result_unknown")
        self.assertFalse(f.io.act(action)["performed"])

    def test_failed_observation_invalidates_previous_cache(self):
        f = Fake()
        action = f.action(f.io.observe())
        f.boxes = RuntimeError("OCR")
        f.io.observe()
        self.rejected(f, action, "uncached_or_used_evidence")

    def test_geometry_must_match_image_and_metadata_be_well_formed(self):
        for identity in ((123, 0, 0, 999, 1000, 456), (123, 0, 0, 1000, 1000, 0),
                         (123, 0, 0, 1000, 1000), (True, 0, 0, 1000, 1000, 456)):
            f = Fake()
            f.identity = identity
            with self.assertRaises(ValueError):
                f.io.observe()
            self.assertEqual(f.ocrs, 0)

    def test_snapshot_exception_and_malformed_action_fail_closed(self):
        f = Fake()
        action = f.action(f.io.observe())
        def broken(fake):
            raise RuntimeError("截图失败")
        f.on_snapshot = broken
        self.rejected(f, action)
        for action in (None, {}, {"evidence": None}):
            self.rejected(Fake(), action)


if __name__ == "__main__":
    unittest.main()
