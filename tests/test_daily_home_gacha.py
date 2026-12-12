"""仅使用合成 OCR 和虚拟时钟，不导入 Windows 服务，不操作游戏。"""

from pathlib import Path
import sys
import unittest


MODULE_PATH = Path(__file__).resolve().parents[1] / "mcp_server" / "daily_home_gacha.py"
sys.path.insert(0, str(MODULE_PATH.parent))
import daily_home_gacha as m
import daily_game_io as adapter


def box(text, x=.45, y=.5, score=.99):
    return {"text": text, "score": score, "x": x * 1000, "y": y * 1000,
            "x2": (x + .10) * 1000, "y2": (y + .02) * 1000}


def home():
    # 页面身份只靠顶部 0..0.22h 标签；底部导航不可靠，仅保留作背景噪声。
    # 「抽抽乐」是入口动作的 OCR 目标，不参与主页身份判定。
    return {"boxes": [box("我的小屋", .05, .14), box("好友", .13, .10),
                      box("公会", .19, .06), box("经营管理", .05, .03),
                      box("抽抽乐", .05, .9), box("任务", .05, .5),
                      box("成就", .05, .6), box("商店", .05, .7)],
            "overlay": "none", "layout": ("home", "bright")}


def room():
    return {"boxes": [box("我的小屋", .1, .05), box("调整布局"), box("预设", .6),
                      box("分享设置", .3, .7), box("编辑房间", .6, .7)],
            "overlay": "none", "controls": (("back", (.0906, .0447)),)}


def pool(name=m.POOLS[0], free=True):
    boxes = [box(name, .1, .05), box("查看概率", .7, .7),
             box("抽抽乐记录", .7, .8), box("装备", .05, .4),
             box("服装", .05, .3), box("付费", .75, .04), box("免费", .87, .04)]
    if free:
        boxes.append(box(m.FREE, .3, .9))
    return {"boxes": boxes, "overlay": "none",
            "controls": (("back", (.0906, .0447)),)}


def confirm(name=m.POOLS[0], count=3, button_count=None, with_confirm=True):
    data = pool(name, False)
    data["overlay"] = "dialog"
    data["boxes"] += [box(f"目前有{count}次免费{name}可以抽取。", .3, .3),
                      box("是否全部进行？", .4, .4),
                      box(f"免费{count if button_count is None else button_count}次", .4, .6),
                      box("取消", .3, .7)]
    if with_confirm:
        data["boxes"].append(box("确认", .6, .6))
    return data


def animation(token="动画一"):
    return {"overlay": "animation", "boxes": [box("跳过", .8, .05), box(token),
            box("角色"), box("特效"), box("背景")]}


def ticket():
    return {"overlay": "dialog", "boxes": [box("抽抽乐券", .4, .3),
            box("可免费抽1次的抽抽乐券。", .35, .4), box("查看获取途径", .4, .5),
            box("关闭", .65, .3), box("道具", .4, .6)]}


def result_page():
    # 仅测试已获适配器证明的结果；当前真实适配器不会签发此凭据。
    return {"overlay": "result", "layout": ("ticket_result_source",),
            "boxes": [box("付费", .75, .04), box("免费", .87, .04),
                      box("23/100", .4, .5), box("返回", .02, .05)]}


def twice(*frames):
    return [f for frame in frames for f in (frame, frame)]


class FakeIO:
    def __init__(self, frames, delay=.05, receipts=None):
        self.frames = list(frames)
        self.delay = delay
        self.now = 100.0
        self.count = 0
        self.actions = []
        self.receipts = receipts

    def clock(self):
        return self.now

    def observe(self):
        index = min(self.count, len(self.frames) - 1)
        data = self.frames[index]
        self.count += 1
        captured = self.now
        self.now += data.get("delay", self.delay)
        return m.analyze(data["boxes"], 1000, 1000,
                         frame_id=data.get("frame_id", self.count),
                         captured_at=data.get("captured_at", captured),
                         window=data.get("window", (1, 10, 20, 1000, 1000)),
                         foreground=data.get("foreground", True),
                         full_ocr=data.get("full_ocr", True), overlay=data["overlay"],
                         layout=data.get("layout", ()), controls=data.get("controls", ()))

    def act(self, action):
        self.actions.append(action)
        if self.receipts:
            return self.receipts(action)
        return {"performed": True, "guarded": True, "frame_id": action["evidence"]["frame_id"]}

    def run(self, kind="gacha", **kwargs):
        fn = m.run_daily_house if kind == "house" else m.run_daily_free_gacha
        return fn(self.observe, self.act, clock=self.clock, **kwargs)


class AdapterIO(FakeIO):
    """只注入内存截图、合成 OCR 和记录点击，验证真实适配门禁。"""

    def __init__(self, frames):
        super().__init__(frames)
        from PIL import Image
        image = Image.new("RGB", (1000, 1000), (190, 190, 190))
        self.clicks = []
        self.io = adapter.GameIO(
            lambda: (image, (1, 10, 20, 1000, 1000, 2), True),
            self.ocr, lambda x, y: self.clicks.append((x, y)), clock=self.clock)

    def ocr(self, image):
        data = self.frames[min(self.count, len(self.frames) - 1)]
        self.count += 1
        self.now += self.delay
        return data["boxes"]

    def observe(self):
        return self.io.observe()

    def act(self, action):
        self.actions.append(action)
        return self.io.act(action)


def draw_frames(name):
    return twice(pool(name), confirm(name), animation(), animation("动画二"),
                 ticket(), result_page(), pool(name, False))


class DailyTests(unittest.TestCase):
    def test_front_identity_uses_top_band_and_blocks_other_pages(self):
        def frame(boxes, layout=("home", "bright")):
            # 即便布局声称 home/bright，仍必须靠顶部 OCR 标签证据。
            return m.analyze(boxes, 1000, 1000, frame_id="front", captured_at=100.,
                             window=(1, 10, 20, 1000, 1000), foreground=True,
                             full_ocr=True, overlay="none", layout=layout)

        bottom = [box("任务", .05, .5), box("成就", .05, .6),
                  box("商店", .05, .7), box("抽抽乐", .05, .9)]
        self.assertNotEqual(m._scene(frame(bottom)), "home")
        self.assertNotEqual(m._scene(frame(bottom + [box("我的小屋", .05, .14)])), "home")
        self.assertEqual(m._scene(frame(home()["boxes"])), "home")
        self.assertNotEqual(m._scene(frame(home()["boxes"], layout=())), "home")
        for marker in ("公会商店", "格鲁菲餐厅", "累计奖励"):
            with self.subTest(marker=marker):
                self.assertNotEqual(
                    m._scene(frame(home()["boxes"] + [box(marker, .6, .5)])), "home")

    def test_house_entry_uses_verified_icon_offset(self):
        data = home()
        f = m.analyze(data["boxes"], 1000, 1000, frame_id="icon", captured_at=100.,
                      window=(1, 10, 20, 1000, 1000), foreground=True,
                      full_ocr=True, overlay="none", layout=data["layout"])
        label = m._one(f, "我的小屋", m._top)
        icon = m.house_icon(f)
        self.assertIsNotNone(icon)
        self.assertAlmostEqual(icon[0], label.point[0])
        self.assertAlmostEqual(icon[1], label.point[1] - m.FRONT_ICON_DY)

    def test_house_happy_path(self):
        io = FakeIO(twice(home(), room(), home()))
        r = io.run("house")
        self.assertEqual(r["status"], "completed")
        self.assertTrue(r["returned_home"])
        self.assertTrue(r["completed"])
        self.assertEqual(r["visited"], ["house"])
        self.assertEqual([a["name"] for a in io.actions], ["enter_house", "leave_house"])
        self.assertFalse(r["submission_attempted"])

    def test_house_already_in_room(self):
        io = FakeIO(twice(room(), home()))
        self.assertTrue(io.run("house")["completed"])
        self.assertEqual(len(io.actions), 1)

    def test_house_title_alone_is_not_room(self):
        data = home()
        data["boxes"] = [box("我的小屋", .1, .05), box("活动"), box("任务"),
                         box("设置"), box("商店")]
        io = FakeIO(twice(data))
        self.assertFalse(io.run("house")["completed"])
        self.assertEqual(io.actions, [])

    def test_home_with_unknown_dialog_is_blocked(self):
        data = home()
        data["overlay"] = "dialog"
        data["boxes"].append(box("是否领取奖励"))
        io = FakeIO(twice(data))
        self.assertEqual(io.run("house")["status"], "unsafe")
        self.assertEqual(io.actions, [])

    def test_gacha_both_pools_happy_path(self):
        io = FakeIO(twice(home()) + draw_frames(m.POOLS[0]) + draw_frames(m.POOLS[1]) + twice(home()))
        r = io.run()
        self.assertEqual(r["status"], "completed")
        self.assertTrue(r["completed"] and r["returned_home"])
        self.assertFalse(r["result_unknown"])
        self.assertEqual(r["visited"], list(m.POOLS))
        for p in r["pools"].values():
            self.assertTrue(p["completed"] and p["submission_attempted"])
            self.assertEqual(p["status"], "drawn")
        self.assertEqual(sum(a["consuming"] for a in io.actions), 2)
        self.assertEqual(sum(a["name"] == "skip" for a in io.actions), 4)
        for a in io.actions:
            self.assertTrue(all(0 <= n < 1 for n in a["point"]))
            self.assertIn("boxes", a["evidence"])
            self.assertIn("window", a["evidence"])
        first = io.actions[0]
        self.assertEqual(first["point"], (.10, .91))

    def test_no_free_two_full_fresh_reads_per_pool(self):
        io = FakeIO(twice(home(), pool(m.POOLS[0], False), pool(m.POOLS[1], False), home()))
        r = io.run()
        self.assertEqual(r["status"], "completed")
        self.assertEqual(io.count, 8)
        self.assertFalse(r["submission_attempted"])
        self.assertTrue(all(p["status"] == "no_free" for p in r["pools"].values()))

    def test_empty_ocr_is_not_no_free(self):
        io = FakeIO(twice(home()) + [{"boxes": [], "overlay": "none"}])
        r = io.run()
        self.assertFalse(r["completed"])
        self.assertFalse(r["pools"][m.POOLS[0]]["completed"])
        self.assertEqual(len(io.actions), 1)

    def test_incomplete_ocr_is_not_no_free(self):
        data = pool(free=False)
        data["full_ocr"] = False
        io = FakeIO(twice(home(), data))
        self.assertFalse(io.run()["completed"])
        self.assertEqual(len(io.actions), 1)

    def test_sparse_ocr_is_not_no_free(self):
        data = pool(free=False)
        data["boxes"] = data["boxes"][:2]
        io = FakeIO(twice(home(), data))
        self.assertFalse(io.run()["completed"])

    def test_wrong_first_pool_does_not_click_free(self):
        io = FakeIO(twice(home(), pool(m.POOLS[1])))
        r = io.run()
        self.assertFalse(r["completed"])
        self.assertEqual([a["name"] for a in io.actions], ["enter_gacha"])

    def test_unknown_start_is_not_navigated(self):
        data = {"overlay": "none", "boxes": [box(t) for t in ("战斗", "回合", "技能", "攻击", "防御")]}
        io = FakeIO(twice(data))
        self.assertEqual(io.run()["status"], "unsafe")
        self.assertEqual(io.actions, [])

    def test_gacha_cannot_start_inside_pool(self):
        io = FakeIO(twice(pool()))
        self.assertEqual(io.run()["status"], "unsafe")
        self.assertEqual(io.actions, [])

    def test_unknown_confirmation_stops(self):
        data = confirm()
        data["boxes"] = [b for b in data["boxes"] if b["text"] != "免费3次"]
        io = FakeIO(twice(home(), pool(), data))
        r = io.run()
        self.assertEqual(r["status"], "unsafe")
        self.assertFalse(r["submission_attempted"])

    def test_confirmation_wrong_pool_stops(self):
        io = FakeIO(twice(home(), pool(), confirm(m.POOLS[1])))
        self.assertFalse(io.run()["submission_attempted"])

    def test_unprompted_confirmation_has_no_source_chain(self):
        io = FakeIO(twice(home(), confirm()))
        self.assertFalse(io.run()["submission_attempted"])
        self.assertEqual(len(io.actions), 1)

    def test_repeated_confirmation_never_resubmits(self):
        io = FakeIO(twice(home(), pool(), confirm(), confirm()))
        r = io.run()
        self.assertEqual(r["status"], "result_unknown")
        self.assertTrue(r["submission_attempted"] and r["result_unknown"])
        self.assertEqual(sum(a["consuming"] for a in io.actions), 1)

    def test_unknown_result_stops_without_click(self):
        data = {"overlay": "result", "boxes": [box(t) for t in ("付费", "免费", "23/100", "角色", "背景")]}
        io = FakeIO(twice(home(), pool(), confirm(), data))
        r = io.run()
        self.assertTrue(r["result_unknown"])
        self.assertEqual(io.actions[-1]["name"], "submit_free")

    def test_paid_barrier_before_submit(self):
        for text in ("购买钻石", "充值", "支付100", "消耗抽抽乐券", "付费抽抽乐"):
            with self.subTest(text=text):
                data = confirm()
                data["boxes"].append(box(text))
                io = FakeIO(twice(home(), pool(), data))
                r = io.run()
                self.assertEqual(r["status"], "unsafe")
                self.assertFalse(r["submission_attempted"])

    def test_paid_barrier_after_submit(self):
        data = ticket()
        data["boxes"].append(box("充值"))
        io = FakeIO(twice(home(), pool(), confirm(), data))
        self.assertTrue(io.run()["result_unknown"])
        self.assertEqual(io.actions[-1]["name"], "submit_free")

    def test_fuzzy_low_confidence_and_substring_free_rejected(self):
        for text, score in (("所有免费抽抽了", .99), ("所有免费抽抽乐！", .99),
                            ("免费抽抽乐", .99), (m.FREE, .7), ("所有免贵抽抽乐", .99)):
            with self.subTest(text=text, score=score):
                data = pool(free=False)
                data["boxes"].append(box(text, .3, .9, score))
                io = FakeIO(twice(home(), data))
                r = io.run()
                self.assertEqual(r["status"], "unsafe")
                self.assertEqual(len(io.actions), 1)
                self.assertFalse(r["pools"][m.POOLS[0]]["completed"])

    def test_duplicate_free_entry_rejected(self):
        data = pool()
        data["boxes"].append(box(m.FREE, .6, .9))
        io = FakeIO(twice(home(), data))
        self.assertEqual(io.run()["reason"], "ambiguous_free_entry")

    def test_timeout_includes_ocr_time_and_never_clicks_after(self):
        io = FakeIO(twice(home()), delay=.6)
        r = io.run(timeout=1)
        self.assertEqual(r["status"], "timeout")
        self.assertEqual(io.actions, [])

    def test_timeout_before_result_is_unknown(self):
        io = FakeIO(twice(home(), pool(), confirm()) + [{"boxes": [], "overlay": "loading", "delay": 1.1}])
        r = io.run(timeout=1)
        self.assertEqual(r["reason"], "timeout")
        self.assertTrue(r["result_unknown"])
        self.assertEqual(io.actions[-1]["name"], "submit_free")

    def test_timeout_values_validated(self):
        for timeout in (float("nan"), float("inf"), -1, 0, 601, True, "5"):
            with self.subTest(timeout=timeout):
                io = FakeIO(twice(home()))
                with self.assertRaises(ValueError):
                    io.run(timeout=timeout)
                self.assertEqual(io.count, 0)

    def test_unchanged_home_navigation_never_repeated(self):
        io = FakeIO(twice(home()))
        r = io.run("house", timeout=.5)
        self.assertEqual(r["status"], "timeout")
        self.assertEqual(len(io.actions), 1)

    def test_unchanged_animation_not_blind_clicked(self):
        io = FakeIO(twice(home(), pool(), confirm(), animation(), animation()))
        r = io.run()
        self.assertEqual(r["reason"], "unchanged_screen")
        self.assertEqual(sum(a["name"] == "skip" for a in io.actions), 1)
        self.assertTrue(r["result_unknown"])

    def test_dry_run_never_inputs(self):
        io = FakeIO(twice(home()))
        r = io.run(dry_run=True)
        self.assertEqual(r["status"], "dry_run")
        self.assertEqual(io.actions, [])
        self.assertFalse(r["completed"])
        self.assertFalse(r["steps"][-1]["attempted"])

    def test_window_geometry_identity_and_foreground(self):
        for patch in ({"window": (1, 11, 20, 1000, 1000)},
                      {"window": (2, 10, 20, 1000, 1000)}, {"foreground": False}):
            with self.subTest(patch=patch):
                changed = home()
                changed.update(patch)
                io = FakeIO([home(), changed])
                self.assertEqual(io.run()["status"], "unsafe")
                self.assertEqual(io.actions, [])

    def test_stale_and_duplicate_frames_rejected(self):
        for patch in ({"frame_id": 1}, {"captured_at": 79.0}, {"captured_at": 200.0}):
            with self.subTest(patch=patch):
                changed = home()
                changed.update(patch)
                io = FakeIO([home(), changed])
                self.assertEqual(io.run()["reason"], "stale_frame")
                self.assertEqual(io.actions, [])

    def test_return_requires_two_frames(self):
        data = home()
        data["foreground"] = False
        io = FakeIO(twice(room()) + [data])
        r = io.run("house")
        self.assertFalse(r["completed"])
        self.assertFalse(r["returned_home"])
        self.assertEqual(len(io.actions), 1)

    def test_free_still_visible_after_result_is_not_success(self):
        io = FakeIO(twice(home(), pool(), confirm(), result_page(), pool()))
        r = io.run()
        self.assertEqual(r["reason"], "free_still_present")
        self.assertTrue(r["result_unknown"])
        self.assertFalse(r["pools"][m.POOLS[0]]["completed"])

    def test_no_free_not_completed_on_single_frame(self):
        bad = {"boxes": [], "overlay": "none"}
        io = FakeIO(twice(home()) + [pool(free=False), bad])
        self.assertFalse(io.run()["pools"][m.POOLS[0]]["completed"])

    def test_consumption_exception_not_retried(self):
        def receipt(action):
            if action["consuming"]:
                raise RuntimeError("合成输入失败")
            return {"performed": True, "guarded": True, "frame_id": action["evidence"]["frame_id"]}
        io = FakeIO(twice(home(), pool(), confirm()), receipts=receipt)
        r = io.run()
        self.assertEqual(r["reason"], "action_error")
        self.assertTrue(r["result_unknown"])
        self.assertEqual(sum(a["consuming"] for a in io.actions), 1)

    def test_missing_guard_receipt_is_not_success(self):
        io = FakeIO(twice(home()), receipts=lambda a: None)
        r = io.run()
        self.assertEqual(r["reason"], "invalid_action_receipt")
        self.assertFalse(r["completed"])

    def test_action_rejected_stops(self):
        io = FakeIO(twice(home()), receipts=lambda a: {
            "performed": False, "guarded": True, "frame_id": a["evidence"]["frame_id"]})
        self.assertEqual(io.run()["reason"], "action_rejected")

    def test_ticket_needs_multiple_keywords(self):
        data = ticket()
        data["boxes"] = [b for b in data["boxes"] if b["text"] != "查看获取途径"]
        io = FakeIO(twice(home(), pool(), confirm(), data))
        self.assertTrue(io.run()["result_unknown"])
        self.assertFalse(any(a["name"] == "close_ticket" for a in io.actions))

    def test_completed_pools_and_return_home_are_independent(self):
        bad = home()
        bad["foreground"] = False
        io = FakeIO(twice(home(), pool(m.POOLS[0], False), pool(m.POOLS[1], False)) + [bad])
        r = io.run()
        self.assertTrue(r["completed"])
        self.assertFalse(r["returned_home"])
        self.assertEqual(r["status"], "unsafe")
        self.assertFalse(r["result_unknown"])

    def test_normal_draw_and_unknown_extra_confirmation_blocked(self):
        for text in ("单抽", "十连", "钻石100", "确认使用道具", "是否购买其他物品"):
            with self.subTest(text=text):
                data = confirm()
                data["boxes"].append(box(text))
                io = FakeIO(twice(home(), pool(), data))
                self.assertFalse(io.run()["submission_attempted"])
                self.assertEqual(io.actions[-1]["name"], "open_free")

    def test_timeout_inside_action_does_not_send_next_input(self):
        io = FakeIO(twice(home()))
        def receipt(action):
            io.now += 2
            return {"performed": True, "guarded": True, "frame_id": action["evidence"]["frame_id"]}
        io.receipts = receipt
        r = io.run(timeout=1)
        self.assertEqual(r["reason"], "timeout")
        self.assertEqual(len(io.actions), 1)

    def test_missing_overlay_attestation_is_blocked(self):
        data = home()
        data["overlay"] = "unknown"
        io = FakeIO(twice(data))
        self.assertEqual(io.run()["status"], "unsafe")
        self.assertEqual(io.actions, [])

    def test_unknown_dialog_cannot_hide_behind_none(self):
        data = home()
        data["boxes"].append(box("是否继续"))
        io = FakeIO(twice(data))
        self.assertEqual(io.run()["status"], "unsafe")
        self.assertEqual(io.actions, [])

    def test_delayed_navigation_does_not_repeat_input(self):
        loading = {"boxes": [], "overlay": "loading"}
        io = FakeIO(twice(home()) + [loading] + twice(home(), room(), home()))
        r = io.run("house")
        self.assertEqual(r["status"], "completed")
        self.assertEqual(sum(a["name"] == "enter_house" for a in io.actions), 1)

    def test_ticket_keywords_do_not_override_unknown_confirmation(self):
        data = ticket()
        data["boxes"].append(box("是否继续操作"))
        io = FakeIO(twice(home(), pool(), confirm(), data))
        r = io.run()
        self.assertTrue(r["result_unknown"])
        self.assertFalse(any(a["name"] == "close_ticket" for a in io.actions))

    def test_real_dialog_authorized_then_unknown_result_preserved(self):
        for name in m.POOLS:
            for with_confirm in (True, False):
                with self.subTest(pool=name, with_confirm=with_confirm):
                    data = confirm(name, with_confirm=with_confirm)
                    frames = twice(home(), pool())
                    if name == m.POOLS[1]:
                        frames = twice(home(), pool(free=False), pool(name))
                    io = AdapterIO(frames + twice(data, animation()))
                    r = io.run()
                    self.assertEqual(r["status"], "result_unknown")
                    self.assertFalse(r["completed"])
                    self.assertEqual(io.actions[-1]["name"], "submit_free")
                    self.assertEqual(io.actions[-1]["evidence"]["scene"], "confirm:" + name)
                    expected = (.65, .61) if with_confirm else (.45, .61)
                    for actual, target in zip(io.actions[-1]["point"], expected):
                        self.assertAlmostEqual(actual, target)
                    self.assertEqual(len(io.clicks), len(io.actions))

    def test_real_adapter_punctuated_ticket_uses_verified_close(self):
        io = AdapterIO(twice(home(), pool(), confirm(), ticket(), result_page()))
        r = io.run()
        self.assertEqual(r["status"], "result_unknown")
        self.assertEqual(io.actions[-1]["name"], "close_ticket")
        self.assertEqual(len(io.clicks), len(io.actions))
        self.assertFalse(any(a["name"] == "leave_result" for a in io.actions))

    def test_real_dialog_wrong_count_or_pool_refused(self):
        cases = [confirm(button_count=2), confirm(m.POOLS[1])]
        background_mismatch = confirm()
        background_mismatch["boxes"][0] = box(m.POOLS[1], .1, .05)
        cases.append(background_mismatch)
        for data in cases:
            with self.subTest(data=data):
                for cls in (FakeIO, AdapterIO):
                    io = cls(twice(home(), pool(), data))
                    self.assertFalse(io.run()["submission_attempted"])
                    self.assertEqual(io.actions[-1]["name"], "open_free")

    def test_real_adapter_no_free_and_house_round_trips(self):
        io = AdapterIO(twice(home(), pool(free=False), pool(m.POOLS[1], False), home()))
        r = io.run()
        self.assertEqual(r["status"], "completed")
        self.assertTrue(r["completed"] and r["returned_home"])
        self.assertTrue(all(p["status"] == "no_free" for p in r["pools"].values()))
        self.assertEqual(io.actions[-1]["point"], adapter.BACK)
        io = AdapterIO(twice(home(), room(), home()))
        self.assertEqual(io.run("house")["status"], "completed")
        self.assertEqual(io.actions[-1]["point"], adapter.BACK)

    def test_house_requires_two_real_options(self):
        for count in (0, 1, 2):
            data = room()
            data["boxes"] = data["boxes"][:count + 1]
            io = FakeIO(twice(data, home()))
            self.assertEqual(io.run("house")["completed"], count == 2)

    def test_missing_back_or_close_never_uses_historical_coordinates(self):
        data = room()
        data["controls"] = ()
        io = FakeIO(twice(data))
        self.assertEqual(io.run("house")["reason"], "missing_control:leave_house")
        self.assertEqual(io.actions, [])
        data = ticket()
        data["boxes"] = [b for b in data["boxes"] if b["text"] != "关闭"]
        io = FakeIO(twice(home(), pool(), confirm(), data))
        self.assertEqual(io.run()["reason"], "missing_control:close_ticket")
        self.assertEqual(io.actions[-1]["name"], "submit_free")
        data["controls"] = (("close", adapter.TICKET_CLOSE),)
        io = FakeIO(twice(home(), pool(), confirm(), data, result_page(), pool(free=False)))
        io.run()
        close = next(a for a in io.actions if a["name"] == "close_ticket")
        self.assertEqual(close["point"], adapter.TICKET_CLOSE)

    def test_equipment_requires_unique_explicit_ocr(self):
        for duplicate in (False, True):
            data = pool(free=False)
            if duplicate:
                data["boxes"].append(box("装备", .05, .5))
            else:
                data["boxes"] = [b for b in data["boxes"] if b["text"] != "装备"]
            io = FakeIO(twice(home(), data))
            self.assertEqual(io.run()["reason"], "missing_control:equipment_tab")
            self.assertEqual(len(io.actions), 1)

    def test_background_paid_buttons_do_not_block_central_free_dialog(self):
        data = confirm()
        data["boxes"] += [box("付费抽1次", .02, .75), box("购买钻石", .88, .6)]
        io = FakeIO(twice(home(), pool(), data, animation()))
        self.assertTrue(io.run()["submission_attempted"])
        self.assertTrue(any(a["name"] == "submit_free" for a in io.actions))

    def test_unknown_animation_and_unproven_result_remain_unknown(self):
        for data in ({"overlay": "unknown", "boxes": animation()["boxes"]},
                     {"overlay": "result", "boxes": result_page()["boxes"]}):
            io = FakeIO(twice(home(), pool(), confirm(), data))
            self.assertEqual(io.run()["status"], "result_unknown")
            self.assertEqual(io.actions[-1]["name"], "submit_free")

    def test_twenty_second_frame_age_preserved(self):
        self.assertEqual(m.MAX_FRAME_AGE, 20.0)
        io = FakeIO(twice(home()), delay=10)
        self.assertEqual(io.run(dry_run=True)["status"], "dry_run")

    def test_analyze_rejects_bad_geometry(self):
        kwargs = dict(frame_id=1, captured_at=1, window=(1, 0, 0, 1000, 1000))
        with self.assertRaises(ValueError):
            m.analyze([box("文字", .99)], 1000, 1000, **kwargs)
        with self.assertRaises(ValueError):
            m.analyze([], float("nan"), 1000, **kwargs)
        with self.assertRaises(ValueError):
            m.analyze([], 500, 1000, **kwargs)


if __name__ == "__main__":
    unittest.main()
