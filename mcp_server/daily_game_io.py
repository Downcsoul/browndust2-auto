"""纯注入的小屋/免费抽 IO 门禁；不导入游戏服务、不读写文件。

同步截图和 OCR 无法被 deadline 中断；在调用前后检查，超时即丢弃证据。
未知结果与动画不推断，不提供其点击授权。click 接收客户区像素，须由调用方
保证其同步执行语义；跨进程截图与点击之间不可能实现操作系统级原子性。
"""

from dataclasses import dataclass
import math
import re
import time
import uuid

from PIL import Image, ImageChops, ImageStat

try:
    from . import daily_home_gacha as protocol
except ImportError:
    import daily_home_gacha as protocol


ACTIONS = frozenset({"enter_house", "leave_house", "enter_gacha", "equipment_tab",
                     "leave_gacha", "open_free", "submit_free", "close_ticket",
                     "leave_result", "skip"})
BACK = (.0906, .0447)
TICKET_CLOSE = (.7398, .3062)
# 主页证据只取顶部 0..0.22h 的标签（工会 / 经营管理 MCP 真机验证结论）。
# 底部「任务 / 成就 / 商店」在立绘前台读不到，绝不再用作页面身份判据。
HOME_KEYS = protocol.FRONT_MARKERS
ROOM_KEYS = ("调整布局", "预设", "分享设置", "编辑房间")
# 页面身份证据取自「当前帧 OCR 文字框内部」，而不是固定的大片背景区域。
# 真机 2026-12-01（2560x1476）：前台立绘轮播 / 淡入淡出让整屏背景变化
# 51%–90%（左侧 mean 85.9 / 顶部 49.9 / 中央 89.5），但文字框内部只有
# mean 0.36–2.52、点击点邻域 mean 0.88。用大区域像素比对会把同一页面的
# 背景动画误判成页面切换；改为比文字框后，页面切换、弹窗遮挡文字、
# 黑帧转场（文字消失）仍会被拒绝，背景动画则不再误伤。


def _finite(value):
    return (isinstance(value, (float, int)) and not isinstance(value, bool)
            and math.isfinite(value))


def _pixels(rect, size):
    w, h = size
    x, y, x2, y2 = rect
    return (max(0, int(x * w)), max(0, int(y * h)),
            min(w, max(int(x * w) + 1, math.ceil(x2 * w))),
            min(h, max(int(y * h) + 1, math.ceil(y2 * h))))


def _one(frame, text, region=lambda p: True):
    boxes = [b for b in frame.boxes if b.score >= .90 and b.text == text and region(b.point)]
    return boxes[0] if len(boxes) == 1 else None


def _strip_stat(image, rect):
    """文字框外围四条背景带的灰度均值与亮像素占比，不含文字框本身。"""
    x, y, x2, y2 = _pixels(rect, image.size)
    dx, dy = max(2, int(image.width * .012)), max(2, int(image.height * .012))
    strips = ((x - dx, y - dy, x2 + dx, y), (x - dx, y2, x2 + dx, y2 + dy),
              (x - dx, y, x, y2), (x2, y, x2 + dx, y2))
    values = []
    for a, b, c, d in strips:
        crop = image.crop((max(0, a), max(0, b), min(image.width, c), min(image.height, d)))
        if crop.width and crop.height:
            values.extend(crop.convert("L").histogram())
    if not values:
        return None
    total = sum(values)
    light = sum(sum(values[i:i + 256][96:]) for i in range(0, len(values), 256))
    mean = sum((i % 256) * count for i, count in enumerate(values)) / max(1, total)
    return mean, light / max(1, total)


def _bright(image, boxes):
    """room / pool 仍要求每个控件框都亮，不让暗遮罩蒙混过关。"""
    if not boxes:
        return False
    for box in boxes:
        stat = _strip_stat(image, box.rect)
        if stat is None or stat[0] < 105 or stat[1] < .65:
            return False
    return True


FRONT_BRIGHT_MEAN = 85.0
FRONT_BRIGHT_LIGHT = .40
FRONT_CENTRE_MEAN_MIN = 120.0


def _centre_mean(image):
    w, h = image.size
    crop = image.crop((int(w * .30), int(h * .30),
                       int(w * .70), int(h * .70))).convert("L")
    return sum(i * c for i, c in enumerate(crop.histogram())) / (crop.width * crop.height)


def _front_bright(image, boxes):
    """前台：中央非黑 + 多数标签框达标，容忍单个图标的动效暗帧。

    真机 2026-12-01 连续 6 帧（2560x1476）实测：
    * 正常帧三框 mean 156..215，中央 159..215；
    * 局部特效帧：左上图标 29 / 107 / 185，中央仍 172.9 —— 应放行；
    * 整屏黑帧／转场：三框 6..11，中央 0 —— 必须拒绝。
    因此用中央亮度门槛区分「整页遮罩/黑帧」，用严格多数决容忍局部特效；
    阈值 85 / .40 取自深色圆形图标的真机读数。room / pool 不受影响，
    仍使用 _bright 的全票制 105 / .65。
    """
    if len(boxes) < 2 or _centre_mean(image) < FRONT_CENTRE_MEAN_MIN:
        return False
    passed = 0
    for box in boxes:
        stat = _strip_stat(image, box.rect)
        if stat and stat[0] >= FRONT_BRIGHT_MEAN and stat[1] >= FRONT_BRIGHT_LIGHT:
            passed += 1
    # 至少 2/3 的标签框达标：3 框允许 1 个动效暗框，5 框则不允许 2 个同时暗。
    return passed >= 2 and passed * 3 >= len(boxes) * 2


LAYOUT_CENTRE_MEAN_MIN = 60.0


def _layout_bright(image, boxes):
    """room / pool：中央非黑 + 严格多数控件框达标，容忍深色标题栏。

    真机 2026-12-01 小屋页：中央 mean 94.06，「我的小屋」标题 54.16/0.06
    （压在深色顶栏上），「调整布局 / 预设 / 分享设置 / 编辑房间」则分别为
    156.14/.67、171.26/.75、155.19/.67、218.0/1.0。旧全票制会被深色标题
    一票否决，把已确认的房间页判成 unknown。多数决放行，而整屏黑帧、
    半透明遮罩（中央 0–45）仍被中央门槛拒绝。
    """
    if (not boxes or len(boxes) < 2
            or _centre_mean(image) < LAYOUT_CENTRE_MEAN_MIN):
        return False
    passed = 0
    for box in boxes:
        stat = _strip_stat(image, box.rect)
        if stat and stat[0] >= 105 and stat[1] >= .65:
            passed += 1
    return passed * 3 >= len(boxes) * 2


def _dialog(frame):
    central = [b for b in frame.boxes if b.score >= .90 and protocol._central(b.point)]
    prompts = [re.fullmatch(r"目前有([1-9]\d*)次免费(服装|装备)抽抽乐可以抽取[。！!]?", b.text)
               for b in central]
    prompts = [m for m in prompts if m]
    if len(prompts) != 1:
        return None
    count, kind = prompts[0].groups()
    pool = kind + "抽抽乐"
    question = [b for b in central if b.text in ("是否全部进行", "是否全部进行？", "是否全部进行?")]
    free = [b for b in central if b.text == "免费" + count + "次"]
    if len(question) == len(free) == 1:
        return pool, free[0]
    return None


def _classify(frame, image):
    ticket = all(_one(frame, t, protocol._central) for t in
                 ("抽抽乐券", "可免费抽1次的抽抽乐券", "查看获取途径"))
    dialog = _dialog(frame)
    if ticket and not dialog and not any("是否" in b.text or "确认" in b.text for b in frame.boxes):
        return "dialog", ("ticket",), (("close", TICKET_CLOSE),)
    if dialog and not ticket:
        return "dialog", ("free_dialog:" + dialog[0],), ()
    if any(any(t in b.text for t in ("是否", "确认", "关闭", "免费服装", "免费装备",
                                     "抽抽乐券", "跳过", "结果", "加载", "购买", "充值", "消耗", "支付"))
           for b in frame.boxes):
        return "unknown", (), ()
    home_boxes = [b for b in (_one(frame, t, protocol._top) for t in HOME_KEYS) if b]
    home_ok = (len(home_boxes) >= 2
               and _one(frame, "我的小屋", protocol._top) is not None
               and not protocol._front_hit(frame, protocol.FRONT_BLOCKERS)
               and _front_bright(image, home_boxes))
    room = _one(frame, "我的小屋", protocol._house_title)
    room_options = [_one(frame, t) for t in ROOM_KEYS]
    titles = [_one(frame, p, protocol._title) for p in protocol.POOLS]
    pool = next((p for p, b in zip(protocol.POOLS, titles) if b), None) if sum(bool(b) for b in titles) == 1 else None
    pool_boxes = [_one(frame, "查看概率"), _one(frame, "抽抽乐记录")]
    # 严格优先级：已确认的小屋 / 卡池页压过背景可能透出的前台标签，
    # 避免同一帧出现两个候选而退化成 unknown。
    candidates = []
    if room and sum(bool(b) for b in room_options) >= 2 and _layout_bright(image, [room] + [b for b in room_options if b]):
        candidates.append(("none", ("room",), (("back", BACK),)))
    if pool and all(pool_boxes) and _layout_bright(image, [b for b in titles if b] + pool_boxes):
        candidates.append(("none", ("pool:" + pool,), (("back", BACK),)))
    if home_ok and not candidates:
        candidates.append(("none", ("home", "bright"), ()))
    return candidates[0] if len(candidates) == 1 else ("unknown", (), ())


@dataclass
class _Evidence:
    frame: object
    image: Image.Image
    identity: tuple
    used: bool = False


class GameIO:
    def __init__(self, snapshot, ocr, click, clock=time.monotonic, pause=time.sleep):
        self.snapshot, self.ocr, self.click = snapshot, ocr, click
        self.clock, self.pause = clock, pause
        self._cached = None

    def _check_time(self, deadline):
        now = self.clock()
        if not _finite(now):
            raise ValueError("无效时钟")
        if deadline is not None and (not _finite(deadline) or now >= deadline):
            raise TimeoutError("deadline")
        return now

    def _snapshot(self):
        image, identity, foreground = self.snapshot()
        identity = tuple(identity)
        if (not isinstance(image, Image.Image) or len(identity) != 6
                or not all(isinstance(v, int) and not isinstance(v, bool) for v in identity)
                or identity[0] <= 0 or identity[5] <= 0 or not isinstance(foreground, bool)
                or identity[3:5] != image.size or min(image.size) <= 0):
            raise ValueError("无效截图身份或几何")
        return image.convert("RGB").copy(), identity, foreground

    def observe(self, deadline=None):
        self._cached = None
        captured = self._check_time(deadline)
        image, identity, foreground = self._snapshot()
        self._check_time(deadline)
        frame_id = uuid.uuid4().hex
        meta = dict(frame_id=frame_id, captured_at=captured, window=identity[:5],
                    foreground=foreground)
        try:
            boxes = self.ocr(image.copy())
            self._check_time(deadline)
            frame = protocol.analyze(boxes, *image.size, full_ocr=True, **meta)
        except TimeoutError:
            raise
        except Exception:
            self._check_time(deadline)
            return protocol.analyze([], *image.size, full_ocr=False, **meta)
        overlay, layout, controls = _classify(frame, image)
        self._check_time(deadline)
        frame = protocol.Observation(frame.boxes, frame.width, frame.height, frame.frame_id,
                                     frame.captured_at, frame.window, frame.foreground, True,
                                     overlay, layout, controls, frame_id)
        # 全屏 OCR 要数秒，而前台立绘持续动画：拿「OCR 前」那张图当输入
        # 门禁基准，点击时必然已过期（真机实测各区域 mean 49–112）。OCR
        # 完成后立刻补截一张同身份、同前台的图作为基准；文字位置在动画中
        # 稳定（0.35s 内框内 mean 仅 0.36–2.52），故仍复用本帧的 OCR 证据。
        gate_image, gate_identity, gate_foreground = self._snapshot()
        self._check_time(deadline)
        if gate_identity != identity or not gate_foreground:
            raise ValueError("gate_frame_mismatch")
        self._cached = _Evidence(frame, gate_image, identity)
        return frame

    __call__ = observe

    def _target(self, frame, name, pool):
        home = "home" in frame.layout and frame.overlay == "none"
        current_pool = next((p for p in protocol.POOLS if "pool:" + p in frame.layout), None)
        box = None
        if name in ("enter_house", "enter_gacha") and home and pool is None:
            if name == "enter_house":
                point = protocol.house_icon(frame)
                return (point, None) if point else None
            box = _one(frame, "抽抽乐", protocol._left)
        elif name == "leave_house" and "room" in frame.layout and pool is None:
            return BACK, None
        elif name == "leave_gacha" and current_pool and pool in (None, current_pool):
            return BACK, None
        elif name == "equipment_tab" and current_pool == protocol.POOLS[0] and pool is None:
            box = _one(frame, "装备", lambda p: p[0] < .20 and .22 < p[1] < .60)
        elif name == "open_free" and current_pool == pool:
            box = _one(frame, protocol.FREE, lambda p: p[1] >= .65)
        elif name == "submit_free" and frame.overlay == "dialog":
            dialog = _dialog(frame)
            if dialog and pool == dialog[0] and "free_dialog:" + pool in frame.layout:
                # 可见背景池名如存在，必须与免费提示属于同一池。
                titles = [p for p in protocol.POOLS if _one(frame, p, protocol._title)]
                if titles and titles != [pool]:
                    return None
                if any(any(t in b.text for t in ("付费", "钻石", "费用", "购买", "消耗", "支付", "抽10次", "抽1次"))
                       for b in frame.boxes if b.point[1] > .18):
                    return None
                box = _one(frame, "确认", protocol._central) or dialog[1]
        elif name == "close_ticket" and frame.overlay == "dialog" and "ticket" in frame.layout:
            return TICKET_CLOSE, None
        return (box.point, box.rect) if box else None

    @staticmethod
    def _same_image(before, after, point, rect, skip=False, boxes=(), *, relaxed=False):
        """比对点击点邻域 + 本帧 OCR 文字框内部，二者都须保持不变。

        boxes 是归一化 rect 序列（页面身份证据）。文字消失 / 被弹窗遮挡 /
        换成别的文字都会让框内像素明显变化，从而拒绝输入；只有立绘背景
        变化时不误拒。没有身份证据时一律不放行。
        """
        x, y = point
        pad = .024 if relaxed else .035
        target = (max(0, x - pad), max(0, y - pad), min(1, x + pad), min(1, y + pad))
        if rect:
            target = (max(0, min(target[0], rect[0] - .01)), max(0, min(target[1], rect[1] - .01)),
                      min(1, max(target[2], rect[2] + .01)), min(1, max(target[3], rect[3] + .01)))
        regions = [(target, True)]
        if not skip:
            if not boxes:
                return False
            regions.extend((region, False) for region in boxes)
        target_mean = 15 if relaxed else 5
        target_changed = .12 if relaxed else .04
        box_mean = 14 if relaxed else 8
        box_changed = .12 if relaxed else .08
        for region, is_target in regions:
            crop = _pixels(region, before.size)
            diff = ImageChops.difference(before.crop(crop), after.crop(crop))
            bands = diff.split()
            delta = ImageChops.lighter(ImageChops.lighter(bands[0], bands[1]), bands[2])
            histogram = delta.histogram()
            changed = sum(histogram[25:]) / (delta.width * delta.height)
            if (ImageStat.Stat(delta).mean[0] > (target_mean if is_target else box_mean)
                    or changed > (target_changed if is_target else box_changed)):
                return False
        return True

    def act(self, action):
        frame_id = None
        attempted = False
        try:
            if not isinstance(action, dict):
                raise ValueError("invalid_action")
            evidence = action.get("evidence")
            if not isinstance(evidence, dict):
                raise ValueError("invalid_evidence")
            frame_id = evidence.get("frame_id")
            cached = self._cached
            if cached is None or cached.used or frame_id != cached.frame.frame_id:
                raise ValueError("uncached_or_used_evidence")
            frame = cached.frame
            deadline = action.get("deadline")
            now = self._check_time(deadline)
            valid_until = evidence.get("valid_until")
            if (not _finite(deadline) or not _finite(valid_until)
                    or not frame.captured_at <= now < valid_until
                    or valid_until > min(deadline, frame.captured_at + protocol.MAX_FRAME_AGE)):
                raise ValueError("expired_evidence")
            expected = {"frame_id": frame.frame_id, "captured_at": frame.captured_at,
                        "window": frame.window, "foreground": frame.foreground,
                        "full_ocr": frame.full_ocr, "overlay": frame.overlay,
                        "scene": protocol._scene(frame), "valid_until": valid_until,
                        "boxes": [{"text": b.text, "score": b.score, "rect": b.rect} for b in frame.boxes]}
            if evidence != expected:
                raise ValueError("forged_evidence")
            if (not frame.foreground or not frame.full_ocr or frame.overlay == "unknown"
                    or (frame.overlay == "none" and protocol._scene(frame) == "unsafe")):
                raise ValueError("unsafe_observation")
            name = action.get("name")
            if (action.get("kind") != "click" or name not in ACTIONS
                    or action.get("consuming") is not (name == "submit_free")):
                raise ValueError("invalid_action")
            point = action.get("point")
            if (not isinstance(point, (tuple, list)) or len(point) != 2
                    or not all(_finite(v) and 0 <= v < 1 for v in point)):
                raise ValueError("invalid_point")
            target = self._target(frame, name, action.get("pool"))
            if target is None or tuple(point) != target[0]:
                raise ValueError("unauthorized_target")
            # 两次新截图都比较像素；最后一次截图后只做门禁和时限检查，不再 OCR 或暂停。
            # 非消费的前台/小屋导航仅比对页面身份文字框（前台顶部 HOME_KEYS /
            # 小屋控制标签），避免前台立绘与活动轮播横幅动画把整屏 OCR 框触发误拒。
            relaxed = name in ("enter_house", "leave_house")
            if name == "enter_house":
                guard_boxes = [
                    b.rect for b in cached.frame.boxes
                    if b.text in HOME_KEYS and protocol._top(b.point)
                ] or [b.rect for b in cached.frame.boxes]
            elif name == "leave_house":
                guard_boxes = [
                    b.rect for b in cached.frame.boxes
                    if b.text in ("我的小屋", *ROOM_KEYS)
                ] or [b.rect for b in cached.frame.boxes]
            else:
                guard_boxes = [b.rect for b in cached.frame.boxes]
            for _ in range(2):
                self._check_time(deadline)
                image, identity, foreground = self._snapshot()
                self._check_time(deadline)
                if identity != cached.identity:
                    raise ValueError("identity_changed")
                if not foreground:
                    raise ValueError("window_not_foreground")
                if not self._same_image(cached.image, image, point, target[1],
                                        name == "skip", guard_boxes,
                                        relaxed=relaxed):
                    raise ValueError("image_changed")
            self._check_time(min(deadline, valid_until))
            cached.used = True
            attempted = True
            result = self.click(min(image.width - 1, math.floor(point[0] * image.width + 1e-9)),
                                min(image.height - 1, math.floor(point[1] * image.height + 1e-9)))
            if result is False:
                raise RuntimeError("click_not_confirmed")
            return {"guarded": True, "frame_id": frame_id, "performed": True, "reason": "clicked"}
        except Exception as error:
            reason = "click_error_result_unknown" if attempted else (
                "deadline" if isinstance(error, TimeoutError) else str(error) or type(error).__name__)
            return {"guarded": True, "frame_id": frame_id, "performed": False, "reason": reason}
