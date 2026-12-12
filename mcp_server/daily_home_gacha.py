"""仅含小屋与免费抽的离线决策层；不导入游戏服务、不读写任何文件。

适配协议（协议版本 1）：
* observe() -> analyze(...) 返回的 Observation。boxes 直接接现有
  _cassette_ocr 的 text/score/x/y/x2/y2 客户区像素框，不启动另一 OCR。
* 每次必须捕获新帧：frame_id 唯一，captured_at 为捕获开始时的 monotonic；
  window=(hwnd,left,top,width,height)，foreground 为实时前台校验。
* full_ocr=True 表示本帧全客户区 OCR 成功且覆盖所有控件区域，不能由
  bool(boxes) 推导。overlay 必须由适配器验证：none/dialog/animation/
  result/loading/unknown。不能因为背景主页文字可见就声称 none；无法确认
  无遮罩时用 unknown。无需也不得再加载第二 OCR。
* 可将 GameIO 实例本身作为 observe，io.act 作为 act；runner 会传 deadline。
  act 复核证据、PID/HWND、客户区几何、前台状态并立即重截图比对（跳过只比按钮区），
  按当前尺寸映射 point=(nx,ny) 至像素。返回 {performed: bool, guarded: True,
  frame_id: 原证据编号}；不接受裸 None。
  若底层不能保证新鲜门禁，不应接线到真实输入。提交调用异常或回执不明均视为
  已尝试、结果未知，绝不自动重试。超时不能中断同步 IO，适配器也须遵守 deadline。
* 返回 steps（每帧与每次输入尝试）、每池 visited/completed/status、全局
  completed/returned_home/submission_attempted/result_unknown；无每日持久记录。

识别词为保守简体白名单。未验证的语言、房间特征、稀疏结果页返回 unsafe，
不使用货币栏推断结果，不使用模糊识别开启免费入口或确认提交。
"""

from dataclasses import dataclass
from difflib import SequenceMatcher
import math
import re
import time


FREE = "所有免费抽抽乐"
POOLS = ("服装抽抽乐", "装备抽抽乐")
OVERLAYS = {"none", "dialog", "animation", "result", "loading", "unknown"}
MAX_FRAME_AGE = 20.0
MY_HOME_TITLE_RELATIVE_ROI = (.11, .01, .25, .10)
GACHA_KEYS = (*POOLS, "服装", "装备", "查看概率", "抽抽乐记录",
              "本抽抽乐的Pickup对象及日程可能会在后续有所变动",
              "角色和装备在未来可能会通过其他方式重新贩售或发放")

# 主页判据（2026-12-01 工会 / 经营管理 MCP 真机验证）：立绘前台的底部中文
# 导航「任务 / 成就 / 商店」OCR 读不到，只有顶部 0..0.22h 的标签稳定可读。
# 这里复用同一套顶部标记；不得再用底部导航当主页证据。
FRONT_TOP_MAX_Y = .22
FRONT_MARKERS = ("我的小屋", "好友", "公会", "经营管理", "街机游戏")
FRONT_BLOCKERS = (
    "公会商店", "公会成员", "自动翻译", "按最近登录", "公告事项",
    "进入公会联合战", "请输入消息", "格鲁菲餐厅", "常客笔记",
    "累计奖励", "餐馆营业额现状", "渔笼收获情况", "助手工作情况",
    "一键获得", "立刻前往", "一键领取",
)
FRONT_ICON_DY = .043  # 实测：图标中心 = 标签中心 y − 0.043h（同工会 MCP）


@dataclass(frozen=True)
class Box:
    text: str
    score: float
    rect: tuple

    @property
    def point(self):
        x, y, x2, y2 = self.rect
        return ((x + x2) / 2, (y + y2) / 2)


@dataclass(frozen=True)
class Observation:
    boxes: tuple
    width: int
    height: int
    frame_id: object
    captured_at: float
    window: tuple
    foreground: bool
    full_ocr: bool
    overlay: str
    layout: tuple = ()
    controls: tuple = ()
    visual_token: str | None = None


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _text(value):
    text = "".join(str(value).split())
    if text.rstrip("。.") == "可免费抽1次的抽抽乐券":
        return text.rstrip("。.")
    return text


def analyze(boxes, w, h, *, frame_id, captured_at, window,
            foreground=False, full_ocr=False, overlay="unknown", layout=(), controls=(), visual_token=None):
    """校验和归一化已有 RapidOCR 框；不自行截图或运行 OCR。"""
    if not all(_finite(n) and n > 0 for n in (w, h)):
        raise ValueError("无效图像尺寸")
    if not _finite(captured_at) or overlay not in OVERLAYS:
        raise ValueError("无效帧元数据")
    if not isinstance(frame_id, (str, int)) or isinstance(frame_id, bool) or frame_id == "":
        raise ValueError("缺少新鲜帧编号")
    window = tuple(window)
    if (len(window) != 5 or not all(_finite(n) for n in window)
            or window[0] <= 0 or window[3:] != (w, h)):
        raise ValueError("窗口几何与图像不一致")
    if not all(isinstance(b, bool) for b in (foreground, full_ocr)):
        raise ValueError("门禁标记必须是布尔值")
    output = []
    for item in boxes:
        values = tuple(item[k] for k in ("x", "y", "x2", "y2"))
        score = item["score"]
        if (not all(_finite(v) for v in (*values, score)) or not 0 <= score <= 1):
            raise ValueError("无效 OCR 框")
        x, y, x2, y2 = values
        if not (0 <= x < x2 <= w and 0 <= y < y2 <= h):
            raise ValueError("OCR 框越界")
        output.append(Box(_text(item["text"]), score, (x / w, y / h, x2 / w, y2 / h)))
    if any(not isinstance(flag, str) for flag in layout):
        raise ValueError("布局证据必须为字符串")
    checked_controls = []
    for name, point in controls:
        if name not in {"back", "close"} or len(point) != 2 or not all(
                _finite(v) and 0 <= v < 1 for v in point):
            raise ValueError("无效视觉控件")
        checked_controls.append((name, tuple(point)))
    if visual_token is not None and not isinstance(visual_token, str):
        raise ValueError("视觉帧凭据格式无效")
    return Observation(tuple(output), w, h, frame_id, float(captured_at), window,
                       foreground, full_ocr, overlay, tuple(layout), tuple(checked_controls), visual_token)


def _matches(frame, text, region=None, minimum=.90):
    return [b for b in frame.boxes if b.score >= minimum and b.text == text
            and (region is None or region(b.point))]


def _one(frame, text, region=None):
    matches = _matches(frame, text, region)
    return matches[0] if len(matches) == 1 else None


def _central(point):
    return .20 <= point[0] <= .85 and .20 <= point[1] <= .85


def _title(point):
    return point[0] <= .70 and point[1] <= .20


def _pool(frame):
    titles = [p for p in POOLS if _one(frame, p, _title)]
    if len(titles) != 1:
        return None
    # 按源码的 GACHA_PAGE_KEYWORDS 至少三项确认卡池页，标题必须匹配目标池。
    return titles[0] if _gacha_hits(frame) >= 3 else None


def _free(frame):
    return _one(frame, FREE, lambda p: p[1] >= .65)


def _ambiguous_free(frame):
    # 模糊匹配只能阻止动作，绝不授权点击或证明无免费。
    candidates = [b for b in frame.boxes if b.point[1] > .18 and (
        "免费" in b.text or "所有" in b.text or
        SequenceMatcher(None, b.text, FREE).ratio() >= .65)]
    valid = _free(frame)
    return bool(candidates) and (valid is None or len(candidates) != 1)


def _complete(frame):
    return frame.full_ocr and bool(frame.boxes)


def _left(point):
    return point[0] <= .25 and point[1] > .11


def _top(point):
    """已验证的前台标签带：0..0.22h，左侧图标区。"""
    return point[0] <= .70 and point[1] <= FRONT_TOP_MAX_Y


def _house_title(point):
    x, y, w, h = MY_HOME_TITLE_RELATIVE_ROI
    return x <= point[0] <= x + w and y <= point[1] <= y + h


def _front_hit(frame, markers):
    """Box 级近似匹配 + 长度容差，避免聊天长句里的词被当成页面标签。"""
    for b in frame.boxes:
        if b.score < .90:
            continue
        for marker in markers:
            if marker in b.text and len(b.text) <= len(marker) + 2:
                return True
    return False


def _home(frame):
    # 其它页面（公会聊天、餐厅、经营弹窗）可能透出「我的小屋」背景文字，
    # 因此先排除其它页面的强标记，再要求顶部带的标签组合。
    if "bright" not in frame.layout or _front_hit(frame, FRONT_BLOCKERS):
        return False
    if _one(frame, "我的小屋", _top) is None:
        return False
    return any(_one(frame, t, _top) for t in FRONT_MARKERS[1:])


def house_icon(frame):
    """主页「我的小屋」入口：标签中心上移 0.043h 才是图标中心（已实测）。"""
    label = _one(frame, "我的小屋", _top)
    if label is None:
        return None
    x, y = label.point
    if y <= FRONT_ICON_DY:
        return None
    return (x, y - FRONT_ICON_DY)


def _gacha_hits(frame):
    texts = [b.text for b in frame.boxes if b.score >= .90]
    return sum(any(t == value or SequenceMatcher(None, t, value).ratio() >= .90
                   for value in texts) for t in GACHA_KEYS)


def _control(frame, name):
    points = [point for key, point in frame.controls if key == name]
    if points:
        return points[0] if len(points) == 1 else None
    text = "返回" if name == "back" else "关闭"
    region = (lambda p: p[0] < .20 and p[1] < .15) if name == "back" else None
    box = _one(frame, text, region)
    return box.point if box else None


def _result_layout(frame):
    currency = any(_one(frame, t, lambda p: p[1] < .18) for t in ("付费", "免费"))
    counter = any(b.score >= .90 and re.fullmatch(r"\d{1,4}/\d{1,4}", b.text)
                  and b.point[1] > .18 for b in frame.boxes)
    return (currency and counter and not _home(frame) and _gacha_hits(frame) < 3
            and not _pool(frame) and not any(_one(frame, t) for t in
                ("抽抽乐券", "可免费抽1次的抽抽乐券", "查看获取途径"))
            and _control(frame, "back") is not None)


def _scene(frame):
    # 只拦中央弹窗消费文本，不把背景付费按钮或顶部货币栏当作消费提示。
    if frame.overlay == "dialog" and any(
            _central(b.point) and b.text != "可免费抽1次的抽抽乐券"
            and any(t in b.text for t in
                ("购买", "充值", "購買", "儲值", "支付", "消耗", "付费", "付費",
                 "单抽", "十连", "钻石", "费用", "抽10次", "抽1次"))
            for b in frame.boxes):
        return "unsafe"
    if frame.overlay != "dialog" and any(
            "确认" in b.text or "是否" in b.text for b in frame.boxes):
        return "unsafe"
    if frame.overlay == "loading":
        return "loading"
    if frame.overlay == "unknown" or not _complete(frame):
        return "unknown"
    if frame.overlay == "dialog":
        if any(("确认" in b.text or "是否" in b.text)
               and b.text not in {"确认", "确认抽抽乐", "是否全部进行", "是否全部进行？", "是否全部进行?"}
               for b in frame.boxes):
            return "unsafe"
        if all(_one(frame, t, _central) for t in
               ("抽抽乐券", "可免费抽1次的抽抽乐券", "查看获取途径")):
            if any("确认" in b.text or "是否" in b.text for b in frame.boxes):
                return "unsafe"
            return "ticket"
        prompts = [re.fullmatch(r"目前有([1-9]\d*)次免费(服装|装备)抽抽乐可以抽取[。！!]?", b.text)
                   for b in frame.boxes if b.score >= .90 and _central(b.point)]
        prompts = [match for match in prompts if match]
        questions = [b for b in frame.boxes if b.score >= .90 and _central(b.point)
                     and b.text in {"是否全部进行", "是否全部进行？", "是否全部进行?"}]
        if len(prompts) == len(questions) == 1:
            count, kind = prompts[0].groups()
            pool = kind + "抽抽乐"
            free_buttons = [b for b in frame.boxes if b.score >= .90 and _central(b.point)
                            and re.fullmatch(r"免费[1-9]\d*次", b.text)]
            titles = [p for p in POOLS if _one(frame, p, _title)]
            if (len(free_buttons) == 1 and free_buttons[0].text == "免费" + count + "次"
                    and (not titles or titles == [pool])):
                return "confirm:" + pool
        return "unsafe"
    if frame.overlay == "animation":
        if _one(frame, "跳过", lambda p: p[0] > .70 and p[1] < .20):
            return "animation"
        return "unknown"
    if frame.overlay == "result":
        return "result" if _result_layout(frame) and "ticket_result_source" in frame.layout else "unknown"
    # 未标记弹窗也不能绕过明显确认文字。
    if any(any(t in b.text for t in ("确认", "是否", "关闭", "抽抽乐结果"))
           for b in frame.boxes):
        return "unsafe"
    pool = _pool(frame)
    if pool and _one(frame, "查看概率") and _one(frame, "抽抽乐记录"):
        return "pool:" + pool
    if (_one(frame, "我的小屋", _house_title)
            and sum(bool(_one(frame, t)) for t in
                    ("调整布局", "预设", "分享设置", "编辑房间")) >= 2):
        return "room"
    if _home(frame):
        return "home"
    return "unknown"


def _signature(frame):
    return (_scene(frame), tuple((b.text, round(b.score, 2), b.rect) for b in frame.boxes))


class _Stop(Exception):
    def __init__(self, reason):
        self.reason = reason


class _Run:
    def __init__(self, observe, act, timeout, dry_run, clock):
        self.observe, self.act, self.clock = observe, act, clock
        self.dry_run = dry_run
        self.deadline = clock() + timeout
        self.window = None
        self.last_capture = None
        self.ids = set()
        self.inputs = set()
        self.r = {"protocol": 1, "status": "running", "reason": None,
                  "steps": [], "visited": [], "completed": False,
                  "returned_home": False, "submission_attempted": False,
                  "result_unknown": False, "pools": {}}

    def check_time(self):
        if self.clock() >= self.deadline:
            raise _Stop("timeout")

    def read(self):
        self.check_time()
        if len(self.ids) >= 512:
            raise _Stop("observation_limit")
        try:
            frame = self.observe()
        except Exception:
            raise _Stop("observe_error") from None
        self.r["steps"].append({"kind": "observe", "frame_id": getattr(frame, "frame_id", None)})
        self.check_time()  # OCR 耗时必须计入截止时间。
        if not isinstance(frame, Observation):
            raise _Stop("invalid_observation")
        now = self.clock()
        if (frame.frame_id in self.ids or not _finite(frame.captured_at)
                or not 0 <= now - frame.captured_at <= MAX_FRAME_AGE
                or (self.last_capture is not None and frame.captured_at <= self.last_capture)):
            raise _Stop("stale_frame")
        self.ids.add(frame.frame_id)
        self.last_capture = frame.captured_at
        if not frame.foreground:
            raise _Stop("window_not_foreground")
        if self.window is None:
            self.window = frame.window
        if frame.window != self.window:
            raise _Stop("window_changed")
        scene = _scene(frame)
        self.r["steps"][-1].update(scene=scene, evidence=self.evidence(frame))
        if scene in ("unsafe", "unknown"):
            raise _Stop("unsafe" if scene == "unsafe" else "unknown_screen")
        return frame

    def evidence(self, frame):
        return {"frame_id": frame.frame_id, "captured_at": frame.captured_at,
                "window": frame.window, "foreground": frame.foreground,
                "full_ocr": frame.full_ocr, "overlay": frame.overlay,
                "scene": _scene(frame), "valid_until": min(self.deadline, frame.captured_at + MAX_FRAME_AGE),
                "boxes": [{"text": b.text, "score": b.score, "rect": b.rect} for b in frame.boxes]}

    def stable(self, expected, *, previous=()):
        last = None
        while True:
            frame = self.read()
            state = _scene(frame)
            if state in expected:
                key = (state, bool(_free(frame)), _ambiguous_free(frame))
                if last == key:
                    if state == "home":
                        self.r["returned_home"] = True
                    return frame
                last = key
            elif state == "loading" or state in previous:
                last = None
            else:
                raise _Stop("unexpected_scene:" + state)

    def send(self, frame, name, *, box=None, fallback=None, pool=None, submit=False):
        self.check_time()
        if submit and self.r["pools"][pool]["submission_attempted"]:
            raise _Stop("submission_already_attempted")
        point = box.point if box else fallback
        if point is None or not all(_finite(v) and 0 <= v < 1 for v in point):
            raise _Stop("missing_control:" + name)
        # 相同场景未变化时，不再发送同一导航/跳过/关闭动作。
        key = (name, pool, _signature(frame))
        if key in self.inputs:
            raise _Stop("unchanged_screen")
        action = {"kind": "click", "name": name, "point": point,
                  "pool": pool, "consuming": submit, "deadline": self.deadline,
                  "evidence": self.evidence(frame)}
        step = {"kind": "input", "action": action, "performed": False,
                "attempted": False, "dry_run": self.dry_run}
        self.r["steps"].append(step)
        if self.dry_run:
            raise _Stop("dry_run")
        self.check_time()
        if self.clock() > action["evidence"]["valid_until"]:
            raise _Stop("stale_frame")
        self.inputs.add(key)
        if submit:
            self.r["submission_attempted"] = True
            self.r["pools"][pool]["submission_attempted"] = True
        step["attempted"] = True
        self.r["returned_home"] = False
        try:
            receipt = self.act(action)
        except Exception:
            step["performed"] = None
            raise _Stop("action_error") from None
        if (not isinstance(receipt, dict) or receipt.get("guarded") is not True
                or receipt.get("frame_id") != frame.frame_id
                or not isinstance(receipt.get("performed"), bool)):
            step["performed"] = None
            raise _Stop("invalid_action_receipt")
        step["performed"] = receipt["performed"]
        self.check_time()
        if not receipt["performed"]:
            raise _Stop("action_rejected")

    def back(self, frame, name, pool=None):
        self.send(frame, name, fallback=_control(frame, "back"), pool=pool)

    def finish(self, reason):
        uncertain = any(p["submission_attempted"] and not p["completed"]
                        for p in self.r["pools"].values())
        self.r["result_unknown"] = uncertain
        self.r["reason"] = reason
        self.r["status"] = ("result_unknown" if uncertain else
                            "completed" if reason == "completed" else
                            "dry_run" if reason == "dry_run" else
                            "timeout" if reason == "timeout" else "unsafe")
        for p in self.r["pools"].values():
            p["result_unknown"] = p["submission_attempted"] and not p["completed"]
            if p["result_unknown"]:
                p["status"] = "result_unknown"
        return self.r


def _pool_run(run, frame, pool):
    result = run.r["pools"][pool]
    result["visited"] = True
    run.r["visited"].append(pool)
    if _ambiguous_free(frame):
        raise _Stop("ambiguous_free_entry")
    if not _free(frame):
        result.update(completed=True, status="no_free")
        return frame
    run.send(frame, "open_free", box=_free(frame), pool=pool)
    confirm = run.stable({"confirm:" + pool}, previous={"pool:" + pool})
    # 免费来源链：本池精确入口 -> 同池提示、同次数按钮及全部提示。
    button = _one(confirm, "确认", _central)
    if button is None:
        button = next(b for b in confirm.boxes if b.score >= .90 and _central(b.point)
                      and re.fullmatch(r"免费[1-9]\d*次", b.text))
    run.send(confirm, "submit_free", box=button, pool=pool, submit=True)
    frame = run.stable({"animation", "ticket", "result"})
    while _scene(frame) == "animation":
        run.send(frame, "skip", box=_one(frame, "跳过", lambda p: p[0] > .70 and p[1] < .20), pool=pool)
        frame = run.stable({"animation", "ticket", "result"})
    if _scene(frame) == "ticket":
        run.send(frame, "close_ticket", fallback=_control(frame, "close"), pool=pool)
        frame = run.stable({"result"}, previous={"ticket"})
    if _scene(frame) != "result":
        raise _Stop("unknown_result")
    run.back(frame, "leave_result", pool=pool)
    frame = run.stable({"pool:" + pool}, previous={"result"})
    if _free(frame) or _ambiguous_free(frame):
        raise _Stop("free_still_present")
    result.update(completed=True, status="drawn")
    return frame


def _execute(kind, observe, act, timeout, dry_run, clock):
    if (not _finite(timeout) or not 0 < timeout <= 600
            or not isinstance(dry_run, bool)):
        raise ValueError("timeout 必须是 (0,600] 内有限秒数，dry_run 必须为 bool")
    run = _Run(observe, act, timeout, dry_run, clock)
    if kind == "gacha":
        run.r["pools"] = {p: {"visited": False, "completed": False, "status": "not_visited",
                              "submission_attempted": False, "result_unknown": False} for p in POOLS}
    try:
        frame = run.stable({"home", "room"} if kind == "house" else {"home"})
        if kind == "house":
            if _scene(frame) == "home":
                run.send(frame, "enter_house", fallback=house_icon(frame))
                frame = run.stable({"room"}, previous={"home"})
            run.r["visited"].append("house")
            run.back(frame, "leave_house")
            run.stable({"home"}, previous={"room"})
            run.r["completed"] = True
        else:
            run.send(frame, "enter_gacha", box=_one(frame, "抽抽乐", _left))
            frame = run.stable({"pool:" + POOLS[0]}, previous={"home"})
            frame = _pool_run(run, frame, POOLS[0])
            run.send(frame, "equipment_tab", box=_one(frame, "装备", lambda p: p[0] < .20 and .22 < p[1] < .60))
            frame = run.stable({"pool:" + POOLS[1]}, previous={"pool:" + POOLS[0]})
            frame = _pool_run(run, frame, POOLS[1])
            run.r["completed"] = True
            run.back(frame, "leave_gacha")
            run.stable({"home"}, previous={"pool:" + POOLS[1]})
        return run.finish("completed")
    except _Stop as stop:
        return run.finish(stop.reason)


def run_daily_house(observe, act, timeout=60.0, dry_run=False, *, clock=time.monotonic):
    """从明确主页进入房间并返回；也允许从已确认房间开始。"""
    return _execute("house", observe, act, timeout, dry_run, clock)


def run_daily_free_gacha(observe, act, timeout=120.0, dry_run=False, *, clock=time.monotonic):
    """从主页按服装、装备顺序验证免费流程；各池最多提交一次。"""
    return _execute("gacha", observe, act, timeout, dry_run, clock)
