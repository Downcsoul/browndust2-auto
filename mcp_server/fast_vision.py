"""System 1 (Fast Path) vision primitives tailored for CPU / iGPU Windows hosts.

Provides three local, low-RAM (<300 MB) building blocks with zero game assets
committed to the repository:

1. ``grab_region``: Fast Win32 BitBlt client-area capture (~40 ms full 2.5K,
   <8 ms for sub-regions) with automatic fallback to PIL.ImageGrab.
2. ``FastOcrEngine``: Ryzen/CPU-tuned RapidOCR wrapper. Fixes RapidOCR's default
   ``det_limit_type='min'`` trap that upscaled wide 2560x320 strips to
   5888x736 (~1000 ms -> ~125 ms, ~8x faster) and exposes a ``rec_only`` fast
   path (~8 ms) for tight numeric/label ROIs.
3. ``TemplateStore``: Local, gitignored self-calibrating template cache
   (``mcp_server/.local_cache/``) using OpenCV ``TM_CCOEFF_NORMED`` (~2-10 ms).
   System 2 (VLM) can teach System 1 new UI templates at runtime without ever
   storing copyrighted game sprites in git.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from PIL import Image

DEFAULT_CACHE_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), ".local_cache"
)
_SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9_\-\u4e00-\u9fff]{1,64}$")


def _default_cpu_threads() -> int:
    """Pick an ONNX intra-op thread count suited for 8C/16T CPUs without starving the game."""
    logical = os.cpu_count() or 4
    return max(2, min(8, logical // 2))


@dataclass
class PerfStats:
    """Lightweight in-process latency counters for System 1 / System 2 telemetry."""

    capture_calls: int = 0
    capture_ms_total: float = 0.0
    capture_backends: dict[str, int] = field(default_factory=dict)
    ocr_calls: int = 0
    ocr_rec_only_calls: int = 0
    ocr_ms_total: float = 0.0
    ocr_skipped_unchanged: int = 0
    template_calls: int = 0
    template_hits: int = 0
    template_ms_total: float = 0.0
    system2_escalations: int = 0
    _started_at: float = field(default_factory=time.monotonic)

    def record_capture(self, elapsed_ms: float, *, backend: str = "bitblt") -> None:
        self.capture_calls += 1
        self.capture_ms_total += elapsed_ms
        self.capture_backends[backend] = self.capture_backends.get(backend, 0) + 1

    def record_ocr(self, elapsed_ms: float, *, rec_only: bool = False) -> None:
        self.ocr_calls += 1
        if rec_only:
            self.ocr_rec_only_calls += 1
        self.ocr_ms_total += elapsed_ms

    def record_ocr_skip(self) -> None:
        self.ocr_skipped_unchanged += 1

    def record_template(self, elapsed_ms: float, *, hit: bool) -> None:
        self.template_calls += 1
        if hit:
            self.template_hits += 1
        self.template_ms_total += elapsed_ms

    def record_escalation(self) -> None:
        self.system2_escalations += 1

    def snapshot(self) -> dict[str, Any]:
        def avg(total: float, count: int) -> float:
            return round(total / count, 2) if count else 0.0

        return {
            "uptime_seconds": round(time.monotonic() - self._started_at, 1),
            "capture": {
                "calls": self.capture_calls,
                "avg_ms": avg(self.capture_ms_total, self.capture_calls),
                "total_ms": round(self.capture_ms_total, 1),
                "backends": dict(self.capture_backends),
            },
            "ocr": {
                "calls": self.ocr_calls,
                "rec_only_calls": self.ocr_rec_only_calls,
                "skipped_unchanged": self.ocr_skipped_unchanged,
                "avg_ms": avg(self.ocr_ms_total, self.ocr_calls),
                "total_ms": round(self.ocr_ms_total, 1),
            },
            "template": {
                "calls": self.template_calls,
                "hits": self.template_hits,
                "hit_rate": round(self.template_hits / self.template_calls, 3)
                if self.template_calls
                else 0.0,
                "avg_ms": avg(self.template_ms_total, self.template_calls),
                "total_ms": round(self.template_ms_total, 1),
            },
            "system2_escalations": self.system2_escalations,
        }

    def reset(self) -> None:
        self.capture_calls = 0
        self.capture_ms_total = 0.0
        self.capture_backends.clear()
        self.ocr_calls = 0
        self.ocr_rec_only_calls = 0
        self.ocr_ms_total = 0.0
        self.ocr_skipped_unchanged = 0
        self.template_calls = 0
        self.template_hits = 0
        self.template_ms_total = 0.0
        self.system2_escalations = 0
        self._started_at = time.monotonic()


PERF = PerfStats()


# ---------------------------------------------------------------------------
# Fast screen capture (hwnd-targeted PrintWindow -> Win32 BitBlt -> ImageGrab)
# ---------------------------------------------------------------------------

PW_CLIENTONLY = 0x00000001
PW_RENDERFULLCONTENT = 0x00000002
_PRINTWINDOW_CACHE: dict[int, bool] = {}


def _is_non_black(image: Image.Image, threshold: int = 4) -> bool:
    """Cheap 1/16 subsample brightness check (<0.2 ms) to detect blank PrintWindow frames."""
    arr = np.asarray(image)[::16, ::16]
    return bool(arr.size and int(arr.max()) > threshold)


def _grab_printwindow_client(hwnd: int, width: int, height: int) -> Image.Image:
    """Capture ONLY ``hwnd``'s client surface via DWM PrintWindow.

    Immune to other windows/popups partially covering the game window on
    Windows 10/11 when the client runs in windowed or borderless-windowed mode.
    """
    import ctypes
    import win32gui
    import win32ui

    hdc = win32gui.GetWindowDC(hwnd)
    mfc = None
    save = None
    bmp = None
    try:
        mfc = win32ui.CreateDCFromHandle(hdc)
        save = mfc.CreateCompatibleDC()
        bmp = win32ui.CreateBitmap()
        bmp.CreateCompatibleBitmap(mfc, width, height)
        save.SelectObject(bmp)
        ok = ctypes.windll.user32.PrintWindow(
            int(hwnd), int(save.GetSafeHdc()), PW_CLIENTONLY | PW_RENDERFULLCONTENT
        )
        if not ok:
            raise RuntimeError("PrintWindow returned 0")
        bits = bmp.GetBitmapBits(True)
        return Image.frombuffer("RGB", (width, height), bits, "raw", "BGRX", 0, 1).copy()
    finally:
        if bmp is not None:
            try:
                win32gui.DeleteObject(bmp.GetHandle())
            except Exception:
                pass
        if save is not None:
            try:
                save.DeleteDC()
            except Exception:
                pass
        if mfc is not None:
            try:
                mfc.DeleteDC()
            except Exception:
                pass
        try:
            win32gui.ReleaseDC(hwnd, hdc)
        except Exception:
            pass


def _grab_bitblt(left: int, top: int, width: int, height: int) -> Image.Image:
    import win32con
    import win32gui
    import win32ui

    hdesktop = win32gui.GetDesktopWindow()
    hdc = win32gui.GetWindowDC(hdesktop)
    mfc = None
    save = None
    bmp = None
    try:
        mfc = win32ui.CreateDCFromHandle(hdc)
        save = mfc.CreateCompatibleDC()
        bmp = win32ui.CreateBitmap()
        bmp.CreateCompatibleBitmap(mfc, width, height)
        save.SelectObject(bmp)
        save.BitBlt((0, 0), (width, height), mfc, (left, top), win32con.SRCCOPY)
        bits = bmp.GetBitmapBits(True)
        return Image.frombuffer("RGB", (width, height), bits, "raw", "BGRX", 0, 1).copy()
    finally:
        if bmp is not None:
            try:
                win32gui.DeleteObject(bmp.GetHandle())
            except Exception:
                pass
        if save is not None:
            try:
                save.DeleteDC()
            except Exception:
                pass
        if mfc is not None:
            try:
                mfc.DeleteDC()
            except Exception:
                pass
        try:
            win32gui.ReleaseDC(hdesktop, hdc)
        except Exception:
            pass


def grab_region(
    left: int,
    top: int,
    width: int,
    height: int,
    *,
    hwnd: int | None = None,
    prefer_window_capture: bool = True,
    stats: PerfStats | None = PERF,
) -> Image.Image:
    """Capture a client rectangle in RGB as fast and safely as possible on Windows.

    When ``hwnd`` is provided, prefers DWM ``PrintWindow`` (window-targeted,
    cannot accidentally capture another app's popup over the game). Auto-probes
    on the first frame for each ``hwnd`` and transparently falls back to Win32
    ``BitBlt`` -> ``PIL.ImageGrab`` if a fullscreen renderer returns black.
    """
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid capture size {width}x{height}.")
    w, h = int(width), int(height)
    t0 = time.perf_counter()

    if hwnd is not None and prefer_window_capture:
        key = int(hwnd)
        supported = _PRINTWINDOW_CACHE.get(key)
        if supported is not False:
            try:
                pw_img = _grab_printwindow_client(key, w, h)
                if supported is True or _is_non_black(pw_img):
                    _PRINTWINDOW_CACHE[key] = True
                    if stats is not None:
                        stats.record_capture(
                            (time.perf_counter() - t0) * 1000.0, backend="printwindow"
                        )
                    return pw_img
                # First probe returned black: compare with BitBlt to distinguish
                # an unsupported exclusive-DX window from a genuine black fade.
                bb_img = _grab_bitblt(int(left), int(top), w, h)
                if _is_non_black(bb_img, threshold=10):
                    _PRINTWINDOW_CACHE[key] = False
                if stats is not None:
                    stats.record_capture(
                        (time.perf_counter() - t0) * 1000.0, backend="bitblt"
                    )
                return bb_img
            except Exception:
                _PRINTWINDOW_CACHE[key] = False

    backend = "bitblt"
    try:
        image = _grab_bitblt(int(left), int(top), w, h)
    except Exception:
        from PIL import ImageGrab

        backend = "imagegrab"
        image = ImageGrab.grab(
            bbox=(int(left), int(top), int(left + w), int(top + h)),
            all_screens=True,
        ).convert("RGB")
    if stats is not None:
        stats.record_capture((time.perf_counter() - t0) * 1000.0, backend=backend)
    return image


# ---------------------------------------------------------------------------
# CPU-tuned RapidOCR engine
# ---------------------------------------------------------------------------


def _norm_text(text: Any) -> str:
    return "".join(str(text or "").lower().split())


class FastOcrEngine:
    """Lazily-initialized RapidOCR tuned for wide game UI bands on CPU.

    Key fixes over vanilla ``RapidOCR()``:
    * ``det_limit_type="max"`` + ``det_limit_side_len=1600`` prevents wide
      horizontal bands (e.g. 2560x320) from being upscaled to 5888x736.
    * ``use_cls=False`` skips the 180-degree text orientation classifier (game
      UI text is always upright).
    * ``intra_op_num_threads`` caps ONNX threads to physical core count so the
      game client stays responsive on integrated-GPU laptops.
    * ``rec_only=True`` bypasses the detector completely (~8 ms per crop) for
      known single-line numeric / label boxes.
    """

    def __init__(
        self,
        *,
        det_limit_side_len: int = 1600,
        det_limit_type: str = "max",
        intra_op_num_threads: int | None = None,
        stats: PerfStats | None = PERF,
    ) -> None:
        self.det_limit_side_len = int(det_limit_side_len)
        self.det_limit_type = str(det_limit_type)
        self.intra_op_num_threads = (
            _default_cpu_threads()
            if intra_op_num_threads is None
            else max(1, int(intra_op_num_threads))
        )
        self.stats = stats
        self._engine: Any = None

    def _get_engine(self) -> Any:
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR

            self._engine = RapidOCR(
                det_limit_side_len=self.det_limit_side_len,
                det_limit_type=self.det_limit_type,
                use_cls=False,
                intra_op_num_threads=self.intra_op_num_threads,
            )
        return self._engine

    def run(
        self,
        image: Image.Image,
        *,
        origin: tuple[float, float] = (0, 0),
        scale: float = 1.0,
        border: int = 0,
        rec_only: bool = False,
    ) -> list[dict[str, Any]]:
        """Run OCR on a PIL crop and map boxes back to client coordinates."""
        t0 = time.perf_counter()
        orig_w, orig_h = image.size
        work = image
        if scale != 1.0:
            work = work.resize(
                (max(1, round(orig_w * scale)), max(1, round(orig_h * scale))),
                Image.LANCZOS,
            )
        array = np.asarray(work.convert("RGB"))
        ox, oy = float(origin[0]), float(origin[1])
        if border:
            import cv2

            colour = [int(v) for v in np.median(array.reshape(-1, 3), axis=0)]
            array = cv2.copyMakeBorder(
                array,
                border,
                border,
                border,
                border,
                cv2.BORDER_CONSTANT,
                value=colour,
            )

        engine = self._get_engine()
        if rec_only:
            result, _elapse = engine(array, use_det=False, use_cls=False, use_rec=True)
            boxes: list[dict[str, Any]] = []
            for item in result or []:
                if not item or len(item) < 2:
                    continue
                text, score = str(item[0]), float(item[1])
                boxes.append(
                    {
                        "text": _norm_text(text),
                        "raw": text,
                        "score": score,
                        "x": ox,
                        "y": oy,
                        "x2": ox + orig_w,
                        "y2": oy + orig_h,
                        "cx": ox + orig_w / 2.0,
                        "cy": oy + orig_h / 2.0,
                    }
                )
        else:
            result, _elapse = engine(array, use_det=True, use_cls=False, use_rec=True)
            boxes = []
            for points, text, score in result or []:
                xs = [float(p[0]) for p in points]
                ys = [float(p[1]) for p in points]
                x0 = ox + (min(xs) - border) / scale
                y0 = oy + (min(ys) - border) / scale
                x1 = ox + (max(xs) - border) / scale
                y1 = oy + (max(ys) - border) / scale
                boxes.append(
                    {
                        "text": _norm_text(text),
                        "raw": str(text),
                        "score": float(score),
                        "x": x0,
                        "y": y0,
                        "x2": x1,
                        "y2": y1,
                        "cx": (x0 + x1) / 2.0,
                        "cy": (y0 + y1) / 2.0,
                    }
                )

        if self.stats is not None:
            self.stats.record_ocr((time.perf_counter() - t0) * 1000.0, rec_only=rec_only)
        return boxes


# ---------------------------------------------------------------------------
# Local self-calibrating template cache (System 2 teaches System 1)
# ---------------------------------------------------------------------------


def validate_template_name(name: str) -> str:
    cleaned = str(name or "").strip()
    if not _SAFE_NAME_RE.match(cleaned):
        raise ValueError(
            f"Invalid template name {name!r}: use 1-64 letters, digits, CJK, '_' or '-'."
        )
    return cleaned


class TemplateStore:
    """Local-only template store persisted under ``.local_cache/`` (gitignored).

    Each saved template stores:
    * ``<name>.png``: grayscale patch cropped from the user's live client.
    * ``index.json`` metadata: source ``client_size``, normalized patch centre
      ``rel_center``, default search ``search_roi`` (relative), and creation
      timestamp.

    Multi-scale matching scales the stored patch to the current client height
    (plus small jitter ratios) so a template captured at 2560x1476 still works
    at 1536x864 or 2560x1440.
    """

    def __init__(
        self,
        cache_dir: str = DEFAULT_CACHE_DIR,
        *,
        stats: PerfStats | None = PERF,
    ) -> None:
        self.cache_dir = os.path.abspath(cache_dir)
        self.index_path = os.path.join(self.cache_dir, "index.json")
        self.stats = stats

    def _read_index(self) -> dict[str, Any]:
        try:
            with open(self.index_path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_index(self, data: dict[str, Any]) -> None:
        os.makedirs(self.cache_dir, exist_ok=True)
        tmp = self.index_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(tmp, self.index_path)

    def _patch_path(self, name: str) -> str:
        return os.path.join(self.cache_dir, f"{name}.png")

    def list_templates(self) -> list[dict[str, Any]]:
        index = self._read_index()
        out = []
        for name, meta in sorted(index.items()):
            entry = dict(meta)
            entry["name"] = name
            entry["exists"] = os.path.isfile(self._patch_path(name))
            out.append(entry)
        return out

    def delete(self, name: str) -> bool:
        key = validate_template_name(name)
        index = self._read_index()
        existed = key in index
        index.pop(key, None)
        if existed:
            self._write_index(index)
        path = self._patch_path(key)
        if os.path.isfile(path):
            os.remove(path)
            existed = True
        return existed

    def save_from_frame(
        self,
        name: str,
        frame: Image.Image,
        *,
        cx: float,
        cy: float,
        box_w: int = 56,
        box_h: int = 56,
        search_roi: list[float] | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Crop a grayscale patch centred at (cx, cy) and store it locally."""
        key = validate_template_name(name)
        fw, fh = frame.size
        bw = max(12, min(int(box_w), fw))
        bh = max(12, min(int(box_h), fh))
        x0 = max(0, min(fw - bw, int(round(cx - bw / 2.0))))
        y0 = max(0, min(fh - bh, int(round(cy - bh / 2.0))))
        x1 = x0 + bw
        y1 = y0 + bh
        patch = frame.crop((x0, y0, x1, y1)).convert("L")

        os.makedirs(self.cache_dir, exist_ok=True)
        patch.save(self._patch_path(key), format="PNG")

        meta = {
            "client_size": {"width": int(fw), "height": int(fh)},
            "patch_size": {"width": int(bw), "height": int(bh)},
            "crop_box": [int(x0), int(y0), int(x1), int(y1)],
            "rel_center": [round((x0 + x1) / (2.0 * fw), 5), round((y0 + y1) / (2.0 * fh), 5)],
            "search_roi": list(search_roi) if search_roi is not None else None,
            "note": str(note or ""),
            "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        index = self._read_index()
        index[key] = meta
        self._write_index(index)
        return {"ok": True, "name": key, "meta": meta, "path": self._patch_path(key)}

    def match(
        self,
        name: str,
        frame: Image.Image,
        *,
        roi: list[float] | None = None,
        relative: bool = True,
        threshold: float = 0.85,
        scales: tuple[float, ...] = (1.0, 0.96, 1.04),
        reject_ambiguous: bool = False,
        ambiguity_margin: float = 0.04,
    ) -> dict[str, Any]:
        """Match a cached template against ``frame`` using OpenCV TM_CCOEFF_NORMED."""
        import cv2

        t0 = time.perf_counter()
        key = validate_template_name(name)
        index = self._read_index()
        meta = index.get(key)
        patch_path = self._patch_path(key)
        if not meta or not os.path.isfile(patch_path):
            return {
                "ok": False,
                "matched": False,
                "reason": "template_not_found",
                "name": key,
            }

        fw, fh = frame.size
        eff_roi = roi if roi is not None else meta.get("search_roi")
        eff_rel = relative if roi is not None else True
        if eff_roi is not None:
            rx, ry, rw, rh = [float(v) for v in eff_roi]
            if eff_rel:
                rx, rw = rx * fw, rw * fw
                ry, rh = ry * fh, rh * fh
            x0 = max(0, min(fw - 1, int(round(rx))))
            y0 = max(0, min(fh - 1, int(round(ry))))
            x1 = max(x0 + 1, min(fw, int(round(rx + rw))))
            y1 = max(y0 + 1, min(fh, int(round(ry + rh))))
        else:
            x0, y0, x1, y1 = 0, 0, fw, fh

        haystack = np.asarray(frame.crop((x0, y0, x1, y1)).convert("L"))
        tmpl_raw = np.asarray(Image.open(patch_path).convert("L"))

        src_h = float(meta.get("client_size", {}).get("height") or fh)
        base_scale = fh / src_h if src_h > 0 else 1.0

        best_score = -1.0
        best_loc = (0, 0)
        best_size = (tmpl_raw.shape[1], tmpl_raw.shape[0])
        best_scale = base_scale
        best_map = None

        for jitter in scales:
            s = base_scale * float(jitter)
            tw = max(8, int(round(tmpl_raw.shape[1] * s)))
            th = max(8, int(round(tmpl_raw.shape[0] * s)))
            if tw >= haystack.shape[1] or th >= haystack.shape[0]:
                continue
            if tw == tmpl_raw.shape[1] and th == tmpl_raw.shape[0]:
                tmpl = tmpl_raw
            else:
                interp = cv2.INTER_AREA if s < 1.0 else cv2.INTER_LINEAR
                tmpl = cv2.resize(tmpl_raw, (tw, th), interpolation=interp)
            res = cv2.matchTemplate(haystack, tmpl, cv2.TM_CCOEFF_NORMED)
            _min_v, max_v, _min_l, max_l = cv2.minMaxLoc(res)
            if max_v > best_score:
                best_score = float(max_v)
                best_loc = (int(max_l[0]), int(max_l[1]))
                best_size = (tw, th)
                best_scale = s
                best_map = res
            if best_score >= max(float(threshold) + 0.08, 0.93):
                break

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if best_map is None:
            if self.stats is not None:
                self.stats.record_template(elapsed_ms, hit=False)
            return {
                "ok": False,
                "matched": False,
                "reason": "roi_smaller_than_template",
                "name": key,
                "elapsed_ms": round(elapsed_ms, 2),
            }

        ambiguous = False
        second_score = None
        if reject_ambiguous and best_score >= threshold:
            # Suppress a neighbourhood around the best peak and inspect the runner-up.
            suppressed = best_map.copy()
            px, py = best_loc
            rx_sup = max(4, best_size[0] // 2)
            ry_sup = max(4, best_size[1] // 2)
            suppressed[
                max(0, py - ry_sup) : min(suppressed.shape[0], py + ry_sup + 1),
                max(0, px - rx_sup) : min(suppressed.shape[1], px + rx_sup + 1),
            ] = -1.0
            second_score = float(suppressed.max())
            if best_score - second_score < ambiguity_margin and second_score >= threshold:
                ambiguous = True

        matched = bool(best_score >= threshold and not ambiguous)
        if self.stats is not None:
            self.stats.record_template(elapsed_ms, hit=matched)

        bx = x0 + best_loc[0]
        by = y0 + best_loc[1]
        cx = bx + best_size[0] / 2.0
        cy = by + best_size[1] / 2.0
        reason = "matched" if matched else ("ambiguous_match" if ambiguous else "below_threshold")
        return {
            "ok": matched,
            "matched": matched,
            "reason": reason,
            "name": key,
            "score": round(best_score, 4),
            "second_score": None if second_score is None else round(second_score, 4),
            "threshold": round(float(threshold), 4),
            "scale": round(best_scale, 4),
            "x": int(bx),
            "y": int(by),
            "w": int(best_size[0]),
            "h": int(best_size[1]),
            "cx": round(cx, 1),
            "cy": round(cy, 1),
            "rx": round(cx / fw, 5),
            "ry": round(cy / fh, 5),
            "roi": [x0, y0, x1, y1],
            "elapsed_ms": round(elapsed_ms, 2),
        }
