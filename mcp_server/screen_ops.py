"""Game-agnostic screen primitives for the Brown Dust II MCP server.

Design ideas reimplemented (not copied) from the GPL-3.0 YES-BD2 project:
``press_confirm.py`` (bounded press-and-confirm), ``wait_limits.py`` (stuck vs
loading budgets, still/motion watches), ``ocr_reread.py`` (enlarged / bordered
rereads) and its habit of requiring N agreeing frames before acting.

This module keeps no game text, no template images, no framework and no OCR
backend of its own. Frames, input and OCR are injected as callbacks so every
closed loop can be regression-tested offline without a running game.
"""

from __future__ import annotations

import time
from typing import Any, Callable

# A step that cannot recognise its target gives up after STUCK_SECONDS. A screen
# that keeps changing on its own (loading, auto-walk) is allowed to run longer,
# but never past its budget's cap.
STUCK_SECONDS = 10.0
LOADING_MAX_SECONDS = 45.0
CHANGED_LOAD_SECONDS = 20.0
LOADING_DARK_P95 = 40.0
SCENE_MOVE_MIN_DIFF = 3.0
DEFAULT_POLL = 0.25
MAX_HITS = 5

BUDGET_LIMITS = {
    "stuck": STUCK_SECONDS,
    "loading": LOADING_MAX_SECONDS,
    "changed_load": CHANGED_LOAD_SECONDS,
}
CONDITION_KINDS = {
    "always",
    "screen_changed",
    "screen_unchanged",
    "ocr_contains",
    "ocr_not_contains",
    "screen_dark",
    "screen_bright",
    "template_match",
    "template_not_match",
}
MATCH_MODES = {"contains", "exact", "best"}

_KEY_ALIASES = {
    "escape": "esc", "return": "enter", "arrowup": "up", "arrowdown": "down",
    "arrowleft": "left", "arrowright": "right",
}
_ALLOWED_KEYS = {
    "esc", "enter", "space", "tab", "backspace", "f", "p", "q", "w", "a", "s", "d",
    "up", "down", "left", "right", "1", "2", "3", "4", "5", "6", "7", "8", "9",
}


def clamp_number(value: Any, low: float, high: float, default: float | None = None) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        if default is None:
            raise ValueError(f"expected a number, got {value!r}")
        return float(default)
    if number != number:  # NaN
        return float(low)
    return float(min(max(number, low), high))


def capped(seconds: Any, limit: float = STUCK_SECONDS) -> float:
    """Clamp a caller-supplied wait to the budget for this kind of step."""
    return clamp_number(seconds, 0.0, limit, default=limit)


def scene(frame: Any):
    """A 1/8 grey thumbnail; cheap enough for every polling frame."""
    import numpy as np

    if frame is None:
        return None
    if hasattr(frame, "convert"):
        array = np.asarray(frame.convert("RGB"), dtype=np.float32)
    else:
        array = np.asarray(frame, dtype=np.float32)
    if array.ndim == 3:
        array = array[..., :3].mean(axis=2)
    return array[::8, ::8].astype("float32")


def _scene_diff(before: Any, after: Any) -> float | None:
    if before is None or after is None:
        return None
    if before.shape != after.shape:
        return 255.0
    return float(abs(after - before).mean())


def scene_moved(before: Any, after: Any, min_diff: float = SCENE_MOVE_MIN_DIFF) -> bool:
    diff = _scene_diff(before, after)
    return diff is not None and diff >= min_diff


def frame_p95(frame: Any, roi: tuple[int, int, int, int] | None = None) -> float:
    import numpy as np

    if hasattr(frame, "convert"):
        image = frame.convert("L")
        if roi:
            image = image.crop(roi)
        array = np.asarray(image)
    else:
        array = np.asarray(frame)
        if roi:
            x0, y0, x1, y1 = roi
            array = array[y0:y1, x0:x1]
    return float(np.percentile(array, 95))


def normalise_text(value: Any) -> str:
    return "".join(str(value or "").lower().split())


def resolve_roi(
    roi: Any,
    width: int,
    height: int,
    relative: bool = False,
) -> tuple[int, int, int, int]:
    """Return (x0, y0, x1, y1) in client pixels, clamped to the frame."""
    if roi is None:
        return (0, 0, int(width), int(height))
    if not isinstance(roi, (list, tuple)) or len(roi) != 4:
        raise ValueError("roi must be [x, y, width, height]")
    x, y, w, h = [float(v) for v in roi]
    if relative:
        x, w = x * width, w * width
        y, h = y * height, h * height
    if w <= 0 or h <= 0:
        raise ValueError("roi width and height must be positive")
    x0 = int(round(max(0.0, min(x, width - 1))))
    y0 = int(round(max(0.0, min(y, height - 1))))
    x1 = int(round(min(float(width), x + w)))
    y1 = int(round(min(float(height), y + h)))
    return (x0, y0, max(x0 + 1, x1), max(y0 + 1, y1))


def crop_frame(image: Any, roi: tuple[int, int, int, int]):
    x0, y0, x1, y1 = roi
    return image.crop((x0, y0, x1, y1)), (x0, y0)


def normalise_key(key: Any) -> str:
    normalized = _KEY_ALIASES.get(str(key).strip().lower(), str(key).strip().lower())
    if normalized not in _ALLOWED_KEYS:
        raise ValueError(f"unsupported key {key!r}; the key allowlist is intentionally small")
    return normalized


def parse_action(action: Any) -> dict[str, Any]:
    """One declarative input: click / key / drag. No arbitrary code is accepted."""
    if not isinstance(action, dict):
        raise ValueError("action must be an object with a 'kind'")
    kind = str(action.get("kind", "")).strip().lower()
    try:
        if kind == "click":
            return {"kind": "click", "x": float(action["x"]), "y": float(action["y"])}
        if kind == "key":
            return {"kind": "key", "key": normalise_key(action["key"])}
        if kind == "drag":
            return {
                "kind": "drag",
                "x1": float(action["x1"]), "y1": float(action["y1"]),
                "x2": float(action["x2"]), "y2": float(action["y2"]),
                "duration": clamp_number(action.get("duration", 0.6), 0.05, 5.0, default=0.6),
            }
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"invalid {kind or 'action'} parameters: {exc}") from exc
    raise ValueError(f"unknown action kind {kind!r}; allowed: click, key, drag")


def match_boxes(
    boxes: list[dict[str, Any]] | None,
    texts: Any,
    *,
    match: str = "contains",
    exclude: Any = None,
    min_score: float = 0.6,
) -> list[dict[str, Any]]:
    """Match OCR boxes to caller-supplied words, with an anti-substring guard.

    ``exact`` needs a normalised equality; ``best`` prefers an exact hit and
    otherwise the shortest containing text (closest to the query), flagging it
    as approximate. ``exclude`` drops boxes containing a confusing longer word.
    """
    keys = [normalise_text(t) for t in (texts if isinstance(texts, (list, tuple)) else [texts]) if str(t or "").strip()]
    exclusions = [normalise_text(t) for t in (exclude or []) if str(t or "").strip()]
    mode = match if match in MATCH_MODES else "contains"
    out: list[dict[str, Any]] = []
    for box in boxes or []:
        score = float(box.get("score", 0.0))
        if score < min_score:
            continue
        text = normalise_text(box.get("text") or box.get("raw") or "")
        if not text or any(word and word in text for word in exclusions):
            continue
        hit_key = None
        exact = False
        for key in keys:
            if not key:
                continue
            if text == key:
                hit_key, exact = key, True
                break
            if mode in ("contains", "best") and key in text and hit_key is None:
                hit_key = key
        if mode == "exact" and not exact:
            continue
        if hit_key is None:
            continue
        out.append({
            "key": hit_key,
            "text": text,
            "score": round(score, 3),
            "exact": bool(exact),
            "approx": bool(not exact),
            "x": round(float(box.get("x", 0)), 1),
            "y": round(float(box.get("y", 0)), 1),
            "x2": round(float(box.get("x2", 0)), 1),
            "y2": round(float(box.get("y2", 0)), 1),
            "cx": round(float(box.get("cx", 0)), 1),
            "cy": round(float(box.get("cy", 0)), 1),
        })
    if mode == "best" and out:
        exact_hits = [item for item in out if item["exact"]]
        if exact_hits:
            out = exact_hits
        else:
            out = [min(out, key=lambda item: (len(item["text"]), -item["score"]))]
    return out


def validate_condition(condition: Any) -> str:
    if not isinstance(condition, dict):
        raise ValueError("condition must be an object with a 'kind'")
    kind = str(condition.get("kind", "")).strip().lower()
    if kind not in CONDITION_KINDS:
        raise ValueError(f"unknown condition kind {kind!r}; allowed: {sorted(CONDITION_KINDS)}")
    if kind.startswith("ocr_"):
        words = condition.get("texts", condition.get("text"))
        if words is None or (isinstance(words, str) and not words.strip()):
            raise ValueError(f"{kind} needs 'text' or 'texts'")
    if kind in ("template_match", "template_not_match"):
        name = condition.get("name", condition.get("template"))
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{kind} needs a non-empty 'name'")
    return kind


def evaluate_condition(
    condition: dict[str, Any],
    *,
    frame: Any,
    baseline: Any,
    previous: Any,
    ocr_fn: Callable[..., list[dict[str, Any]]],
    width: int,
    height: int,
    template_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate one declarative screen condition on one frame (pure)."""
    kind = validate_condition(condition)
    roi = resolve_roi(condition.get("roi"), width, height, bool(condition.get("relative", False)))
    evidence: dict[str, Any] = {"kind": kind, "roi": list(roi)}
    observation = kind
    matched = False

    if kind == "always":
        matched = True
    elif kind in ("screen_changed", "screen_unchanged"):
        reference = previous if str(condition.get("ref", "start")).lower() == "previous" else baseline
        min_diff = clamp_number(condition.get("min_diff", SCENE_MOVE_MIN_DIFF), 0.0, 50.0, default=SCENE_MOVE_MIN_DIFF)
        before = scene(crop_frame(reference, roi)[0]) if reference is not None else None
        after = scene(crop_frame(frame, roi)[0])
        diff = _scene_diff(before, after)
        moved = diff is not None and diff >= min_diff
        matched = moved if kind == "screen_changed" else (diff is not None and not moved)
        observation = "moved" if moved else "still"
        evidence.update({"diff": None if diff is None else round(diff, 3), "min_diff": round(min_diff, 3)})
    elif kind in ("template_match", "template_not_match"):
        if template_fn is None:
            raise ValueError("template_fn is not configured for template_match conditions")
        name = str(condition.get("name", condition.get("template"))).strip()
        threshold = clamp_number(condition.get("threshold", 0.85), 0.1, 1.0, default=0.85)
        reject_ambiguous = bool(condition.get("reject_ambiguous", False))
        t_res = template_fn(
            name,
            frame,
            roi=condition.get("roi"),
            relative=bool(condition.get("relative", False)),
            threshold=threshold,
            reject_ambiguous=reject_ambiguous,
        ) or {}
        hit = bool(t_res.get("matched"))
        matched = hit if kind == "template_match" else not hit
        observation = f"{name}:{t_res.get('score', 0.0)}" if hit else f"no:{name}"
        evidence.update({
            "name": name,
            "score": t_res.get("score"),
            "threshold": threshold,
            "reason": t_res.get("reason"),
            "cx": t_res.get("cx"),
            "cy": t_res.get("cy"),
            "elapsed_ms": t_res.get("elapsed_ms"),
        })
    elif kind.startswith("ocr_"):
        scale = clamp_number(condition.get("scale", 1.0), 1.0, 4.0, default=1.0)
        border = int(clamp_number(condition.get("border", 0), 0, 64, default=0))
        min_score = clamp_number(condition.get("min_score", 0.6), 0.0, 1.0, default=0.6)
        mode = str(condition.get("match", "contains")).lower()
        rec_only = bool(condition.get("rec_only", False))
        crop, origin = crop_frame(frame, roi)
        if rec_only:
            try:
                boxes = ocr_fn(crop, origin=origin, scale=scale, border=border, rec_only=True) or []
            except TypeError:
                boxes = ocr_fn(crop, origin=origin, scale=scale, border=border) or []
        else:
            boxes = ocr_fn(crop, origin=origin, scale=scale, border=border) or []
        matches = match_boxes(
            boxes,
            condition.get("texts", condition.get("text")),
            match=mode,
            exclude=condition.get("exclude"),
            min_score=min_score,
        )
        matched = len(matches) > 0 if kind == "ocr_contains" else len(matches) == 0
        observation = matches[0]["text"] if matches else "none"
        evidence.update({
            "box_count": len(boxes), "match_count": len(matches),
            "matches": matches[:3], "scale": scale, "border": border,
            "rec_only": rec_only,
        })
    else:  # screen_dark / screen_bright
        p95 = frame_p95(frame, roi)
        threshold = clamp_number(condition.get("p95", LOADING_DARK_P95), 0.0, 255.0, default=LOADING_DARK_P95)
        matched = p95 < threshold if kind == "screen_dark" else p95 >= threshold
        observation = f"p95={p95:.1f}"
        evidence.update({"p95": round(p95, 1), "threshold": threshold})

    return {
        "matched": bool(matched),
        "kind": kind,
        "observation": observation,
        "evidence": evidence,
    }


def cycle_seen(observations: list[str]) -> bool:
    """True when the last two distinct observations repeat in the same order."""
    seq = [item for item in observations if item and item not in ("none", "always", "moved", "still")]
    if len(seq) < 4:
        return False
    a, b, c, d = seq[-4:]
    return a == c and b == d and a != b


class Evaluator:
    """Owns the baseline frame, motion watch and observation history."""

    def __init__(self, grab: Callable[[], Any], ocr_fn: Callable[..., list[dict[str, Any]]],
                 width: int, height: int, baseline: Any = None,
                 template_fn: Callable[..., dict[str, Any]] | None = None,
                 skip_unchanged_ocr: bool = False,
                 unchanged_ocr_diff: float = 0.8,
                 on_ocr_skip: Callable[[], None] | None = None):
        self.grab = grab
        self.ocr_fn = ocr_fn
        self.template_fn = template_fn
        self.width = int(width)
        self.height = int(height)
        self.baseline = baseline if baseline is not None else grab()
        self.previous = self.baseline
        self._previous_scene = scene(self.baseline)
        self.frames = 1
        self.observations: list[str] = []
        self.last_diff = 0.0
        self.moving = False
        self.skip_unchanged_ocr = bool(skip_unchanged_ocr)
        self.unchanged_ocr_diff = float(unchanged_ocr_diff)
        self._on_ocr_skip = on_ocr_skip
        self._ocr_cache: dict[tuple[Any, ...], tuple[Any, list[dict[str, Any]]]] = {}

    def _roi_fingerprint(self, crop: Any):
        """A 1/4 grey thumbnail for fast unchanged-ROI detection (catches small text flips)."""
        import numpy as np

        if crop is None:
            return None
        if hasattr(crop, "convert"):
            array = np.asarray(crop.convert("L"), dtype=np.float32)
        else:
            array = np.asarray(crop, dtype=np.float32)
            if array.ndim == 3:
                array = array[..., :3].mean(axis=2)
        step = 4 if min(array.shape[:2]) >= 32 else 2
        return array[::step, ::step]

    def _cached_ocr(self, crop: Any, *, origin=(0, 0), scale=1.0, border=0, rec_only=False):
        key = (origin, round(float(scale), 3), int(border), bool(rec_only), getattr(crop, "size", None))
        thumb = self._roi_fingerprint(crop)
        cached = self._ocr_cache.get(key)
        if cached is not None and thumb is not None:
            prev_thumb, prev_boxes = cached
            if prev_thumb.shape == thumb.shape:
                delta = abs(thumb - prev_thumb)
                mean_diff = float(delta.mean())
                max_diff = float(delta.max()) if delta.size else 0.0
                if mean_diff < self.unchanged_ocr_diff and max_diff < 12.0:
                    if self._on_ocr_skip is not None:
                        self._on_ocr_skip()
                    return prev_boxes
        if rec_only:
            try:
                boxes = self.ocr_fn(crop, origin=origin, scale=scale, border=border, rec_only=True) or []
            except TypeError:
                boxes = self.ocr_fn(crop, origin=origin, scale=scale, border=border) or []
        else:
            boxes = self.ocr_fn(crop, origin=origin, scale=scale, border=border) or []
        if thumb is not None:
            self._ocr_cache[key] = (thumb, boxes)
        return boxes

    def read(self, condition: dict[str, Any], *, allow_ocr_cache: bool = True) -> tuple[dict[str, Any], Any]:
        frame = self.grab()
        picture = scene(frame)
        diff = _scene_diff(self._previous_scene, picture)
        self.last_diff = 0.0 if diff is None else round(diff, 3)
        self.moving = diff is not None and diff >= SCENE_MOVE_MIN_DIFF
        use_cache = self.skip_unchanged_ocr and allow_ocr_cache
        result = evaluate_condition(
            condition, frame=frame, baseline=self.baseline, previous=self.previous,
            ocr_fn=self._cached_ocr if use_cache else self.ocr_fn,
            width=self.width, height=self.height,
            template_fn=self.template_fn,
        )
        self.previous = frame
        self._previous_scene = picture
        self.frames += 1
        self.observations.append(result.get("observation", ""))
        return result, frame


def _elapsed(started: float, now: Callable[[], float] = time.monotonic) -> float:
    return round(float(now() - started), 3)


def run_press_and_confirm(
    *,
    ev: Evaluator,
    act: Callable[[dict[str, Any]], None],
    action: dict[str, Any],
    confirm: dict[str, Any],
    still: dict[str, Any] | None = None,
    timeout: float = 3.0,
    retry_after: float = 1.5,
    retries: int = 1,
    poll: float = DEFAULT_POLL,
    sleep: Callable[[float], Any] = time.sleep,
    now: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Press, then demand a screen confirmation; re-press at most once.

    A second press is only made while the screen still looks like it did before
    the first one, so a late success is never consumed twice. Use retries=0 for
    anything that spends a resource.
    """
    started = now()
    wait_seconds = capped(timeout, STUCK_SECONDS)
    pause = clamp_number(poll, 0.05, 2.0, default=DEFAULT_POLL)
    retry_pause = clamp_number(retry_after, 0.0, 10.0, default=1.5)
    attempts = int(clamp_number(retries, 0, 1, default=1))
    still = still or {"kind": "screen_unchanged"}
    validate_condition(confirm)
    validate_condition(still)
    presses = 0
    last: dict[str, Any] = {}

    def result(confirmed: bool, reason: str) -> dict[str, Any]:
        return {
            "confirmed": bool(confirmed),
            "presses": int(presses),
            "reason": reason,
            "elapsed": _elapsed(started, now),
            "frames": int(ev.frames),
            "evidence": last.get("evidence"),
            "observation": last.get("observation"),
        }

    for attempt in range(attempts + 1):
        if attempt:
            check, _frame = ev.read(still)
            last = check
            if not check["matched"]:
                return result(False, "moved-on")
            sleep(retry_pause)
            check, _frame = ev.read(confirm)
            last = check
            if check["matched"]:
                return result(True, "late")
            check, _frame = ev.read(still)
            last = check
            if not check["matched"]:
                return result(False, "moved-on")
        act(action)
        presses += 1
        deadline = now() + wait_seconds
        while True:
            check, _frame = ev.read(confirm)
            last = check
            if check["matched"]:
                return result(True, "confirmed" if presses == 1 else "confirmed-after-retry")
            if now() >= deadline:
                break
            sleep(pause)
    return result(False, "not-confirmed")


def run_wait_for_screen(
    *,
    ev: Evaluator,
    condition: dict[str, Any],
    timeout: float = 10.0,
    budget: str = "stuck",
    poll: float = DEFAULT_POLL,
    sleep: Callable[[float], Any] = time.sleep,
    now: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Wait for a condition under a bounded budget; tell stuck from loading."""
    if budget not in BUDGET_LIMITS:
        raise ValueError(f"unknown budget {budget!r}; allowed: {sorted(BUDGET_LIMITS)}")
    validate_condition(condition)
    limit = capped(timeout, BUDGET_LIMITS[budget])
    pause = clamp_number(poll, 0.05, 2.0, default=DEFAULT_POLL)
    started = now()
    last_progress = started
    motion_seen = False
    last: dict[str, Any] = {}

    def result(ok: bool, reason: str) -> dict[str, Any]:
        return {
            "ok": bool(ok), "reason": reason,
            "elapsed": _elapsed(started, now), "frames": int(ev.frames),
            "budget": budget, "limit_seconds": round(limit, 2),
            "motion_seen": bool(motion_seen), "last_diff": ev.last_diff,
            "evidence": last.get("evidence"), "observation": last.get("observation"),
        }

    while True:
        check, _frame = ev.read(condition)
        last = check
        tick = now()
        if ev.moving:
            last_progress = tick
            motion_seen = True
        if check["matched"]:
            return result(True, "matched")
        if tick - last_progress >= STUCK_SECONDS:
            return result(False, "stuck")
        if tick - started >= limit:
            return result(False, "timeout")
        sleep(pause)


def run_wait_until_stable(
    *,
    ev: Evaluator,
    condition: dict[str, Any],
    hits: int = 2,
    timeout: float = 10.0,
    poll: float = DEFAULT_POLL,
    reject_cycle: bool = True,
    sleep: Callable[[float], Any] = time.sleep,
    now: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Require N agreeing frames before acting; detect a pager that looped."""
    validate_condition(condition)
    required = int(clamp_number(hits, 1, MAX_HITS, default=2))
    limit = capped(timeout, LOADING_MAX_SECONDS)
    pause = clamp_number(poll, 0.05, 2.0, default=DEFAULT_POLL)
    started = now()
    streak = 0
    last: dict[str, Any] = {}

    def result(ok: bool, reason: str) -> dict[str, Any]:
        return {
            "ok": bool(ok), "reason": reason,
            "streak": int(streak), "hits": int(required),
            "elapsed": _elapsed(started, now), "frames": int(ev.frames),
            "observations": ev.observations[-8:],
            "evidence": last.get("evidence"),
        }

    while True:
        check, _frame = ev.read(condition, allow_ocr_cache=False)
        last = check
        streak = streak + 1 if check["matched"] else 0
        if streak >= required:
            return result(True, "stable")
        if reject_cycle and cycle_seen(ev.observations):
            return result(False, "cycled")
        if now() - started >= limit:
            return result(False, "timeout")
        sleep(pause)


def run_guard_action(
    *,
    ev: Evaluator,
    act: Callable[[dict[str, Any]], None],
    guard: dict[str, Any] | list[dict[str, Any]],
    action: dict[str, Any],
    dry_run: bool = False,
    confirm: dict[str, Any] | None = None,
    timeout: float = 3.0,
    poll: float = DEFAULT_POLL,
    sleep: Callable[[float], Any] = time.sleep,
    now: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Verify screen identity before an action with side effects; refuse on mismatch."""
    guards = guard if isinstance(guard, list) else [guard]
    if not guards:
        raise ValueError("guard needs at least one condition")
    for item in guards:
        validate_condition(item)
    if confirm is not None:
        validate_condition(confirm)
    started = now()
    pause = clamp_number(poll, 0.05, 2.0, default=DEFAULT_POLL)
    wait_seconds = capped(timeout, STUCK_SECONDS)
    results: list[dict[str, Any]] = []
    last: dict[str, Any] = {}

    def result(ok: bool, reason: str, clicked: bool, confirmed: bool, failed: int | None = None) -> dict[str, Any]:
        return {
            "ok": bool(ok), "reason": reason, "clicked": bool(clicked),
            "confirmed": bool(confirmed), "failed_guard": failed,
            "guard_results": results, "elapsed": _elapsed(started, now),
            "frames": int(ev.frames), "evidence": last.get("evidence"),
        }

    for index, item in enumerate(guards):
        check, _frame = ev.read(item, allow_ocr_cache=False)
        last = check
        results.append({
            "index": int(index), "kind": check["kind"],
            "matched": bool(check["matched"]), "observation": check["observation"],
            "evidence": check["evidence"],
        })
        if not check["matched"]:
            return result(False, "guard_failed", False, False, failed=index)
    if dry_run:
        return result(True, "guard_passed_dry_run", False, False)
    act(action)
    if confirm is None:
        return result(True, "clicked", True, False)
    deadline = now() + wait_seconds
    while True:
        check, _frame = ev.read(confirm)
        last = check
        if check["matched"]:
            return result(True, "clicked_and_confirmed", True, True)
        if now() >= deadline:
            return result(False, "clicked_not_confirmed", True, False)
        sleep(pause)
