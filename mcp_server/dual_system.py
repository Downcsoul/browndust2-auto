"""Fast-Slow Dual System (System 1 <-> System 2) routing and VLM handoff helpers.

Design for CPU / iGPU hosts (no local VLM weights loaded into RAM):
* **System 1 (Fast local path, 2-130 ms)**:
  1. Cached local OpenCV template (``TemplateStore``, ~2-10 ms)
  2. Tuned local RapidOCR inside a bounded ROI (~8-130 ms)
* **System 2 (Slow cloud/client VLM escalation, 0 MB local RAM)**:
  When System 1 fails (drifting promo ``×``, Story-5 gold ring, unfamiliar
  modal, ``unrecognized_page``), ``build_vlm_inspection`` produces a compact
  annotated screenshot (max 1280 px wide, coordinate grid + Set-of-Mark
  numbered boxes) plus a JSON manifest of exact client coordinates. After
  System 2 resolves a recurring control, it can promote the control back into
  System 1 via ``TemplateStore.save_from_frame``.
"""

from __future__ import annotations

import io
from typing import Any, Callable

import numpy as np
from PIL import Image, ImageDraw

try:
    import fast_vision
    import screen_ops
except ImportError:
    from . import fast_vision, screen_ops


def detect_icon_candidates(
    crop: Image.Image,
    *,
    origin: tuple[int, int] = (0, 0),
    max_candidates: int = 12,
    exclude_boxes: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Find compact high-contrast UI icon candidates that OCR typically misses.

    Targets close buttons (``×``), back arrows, circular rings and isolated
    badges without shipping any game sprites. Purely geometric + contrast based.
    """
    import cv2

    cw, ch = crop.size
    if cw < 24 or ch < 24:
        return []
    gray = np.asarray(crop.convert("L"))
    edges = cv2.Canny(gray, 80, 200)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
    dilated = cv2.dilate(edges, kernel, iterations=1)
    num_labels, _labels, stats, centroids = cv2.connectedComponentsWithStats(
        dilated, connectivity=8
    )

    min_side = max(14, int(round(min(cw, ch) * 0.015)))
    max_side = max(min_side + 10, int(round(min(cw, ch) * 0.14)))
    ox, oy = origin

    def overlaps_existing(x0: float, y0: float, x1: float, y1: float) -> bool:
        for b in exclude_boxes or []:
            bx0, by0, bx1, by1 = (
                float(b.get("x", 0)),
                float(b.get("y", 0)),
                float(b.get("x2", 0)),
                float(b.get("y2", 0)),
            )
            iw = max(0.0, min(x1, bx1) - max(x0, bx0))
            ih = max(0.0, min(y1, by1) - max(y0, by0))
            area = max(1.0, (x1 - x0) * (y1 - y0))
            if (iw * ih) / area >= 0.45:
                return True
        return False

    scored: list[tuple[float, dict[str, Any]]] = []
    for idx in range(1, num_labels):
        x, y, w, h, area = [int(v) for v in stats[idx]]
        if not (min_side <= w <= max_side and min_side <= h <= max_side):
            continue
        aspect = w / float(h)
        if not (0.55 <= aspect <= 1.85):
            continue
        fill = area / float(w * h)
        if not (0.12 <= fill <= 0.82):
            continue
        patch = gray[y : y + h, x : x + w]
        contrast = float(np.percentile(patch, 95) - np.percentile(patch, 10))
        if contrast < 75.0:
            continue

        gx0, gy0, gx1, gy1 = ox + x, oy + y, ox + x + w, oy + y + h
        if overlaps_existing(gx0, gy0, gx1, gy1):
            continue
        cx = ox + float(centroids[idx][0])
        cy = oy + float(centroids[idx][1])
        # Prefer compact, near-square, high-contrast controls.
        squareness = 1.0 - abs(1.0 - aspect)
        score = contrast * (0.5 + 0.5 * max(0.0, squareness))
        scored.append(
            (
                score,
                {
                    "kind": "icon",
                    "text": "",
                    "x": float(gx0),
                    "y": float(gy0),
                    "x2": float(gx1),
                    "y2": float(gy1),
                    "cx": round(cx, 1),
                    "cy": round(cy, 1),
                    "contrast": round(contrast, 1),
                },
            )
        )

    scored.sort(key=lambda pair: -pair[0])
    chosen: list[dict[str, Any]] = []
    for _score, item in scored:
        # Non-maximum suppression by centre distance.
        if any(
            abs(item["cx"] - prev["cx"]) < 24 and abs(item["cy"] - prev["cy"]) < 24
            for prev in chosen
        ):
            continue
        chosen.append(item)
        if len(chosen) >= max_candidates:
            break
    return chosen


def build_vlm_inspection(
    frame: Image.Image,
    *,
    roi: list[float] | None = None,
    relative: bool = True,
    max_width: int = 1280,
    draw_grid: bool = True,
    include_ocr: bool = True,
    include_icons: bool = True,
    max_marks: int = 32,
    ocr_fn: Callable[..., list[dict[str, Any]]] | None = None,
    image_format: str = "jpeg",
    jpeg_quality: int = 82,
) -> dict[str, Any]:
    """Produce a compact annotated image + Set-of-Mark manifest for System 2 (VLM).

    All returned mark coordinates (``cx``, ``cy``, ``box``) are in **full client
    pixels** (and ``rx``, ``ry`` in 0..1 client ratios), even when the returned
    preview image is downscaled to ``max_width`` for fast VLM ingestion.
    """
    fw, fh = frame.size
    x0, y0, x1, y1 = screen_ops.resolve_roi(roi, fw, fh, relative=relative)
    crop = frame.crop((x0, y0, x1, y1)).convert("RGB")
    cw, ch = crop.size

    # Downscale preview first for cheap, fast VLM upload AND faster full-frame OCR/icon detection.
    preview_scale = min(1.0, float(max_width) / float(cw)) if cw > 0 else 1.0
    pw = max(1, int(round(cw * preview_scale)))
    ph = max(1, int(round(ch * preview_scale)))
    work = crop.resize((pw, ph), Image.LANCZOS) if preview_scale < 1.0 else crop

    raw_marks: list[dict[str, Any]] = []
    if include_ocr and ocr_fn is not None:
        ocr_boxes = ocr_fn(work, origin=(0, 0), scale=1.0, border=0) or []
        inv = 1.0 / preview_scale
        for b in ocr_boxes:
            if float(b.get("score", 0.0)) < 0.55:
                continue
            gx0 = x0 + float(b.get("x", 0.0)) * inv
            gy0 = y0 + float(b.get("y", 0.0)) * inv
            gx1 = x0 + float(b.get("x2", 0.0)) * inv
            gy1 = y0 + float(b.get("y2", 0.0)) * inv
            raw_marks.append(
                {
                    "kind": "ocr",
                    "text": str(b.get("raw") or b.get("text") or ""),
                    "score": round(float(b.get("score", 0.0)), 3),
                    "x": gx0,
                    "y": gy0,
                    "x2": gx1,
                    "y2": gy1,
                    "cx": round((gx0 + gx1) / 2.0, 1),
                    "cy": round((gy0 + gy1) / 2.0, 1),
                }
            )

    if include_icons:
        icon_budget = max(4, min(14, max_marks - len(raw_marks) // 2))
        work_excludes = [
            {
                "x": (m["x"] - x0) * preview_scale,
                "y": (m["y"] - y0) * preview_scale,
                "x2": (m["x2"] - x0) * preview_scale,
                "y2": (m["y2"] - y0) * preview_scale,
            }
            for m in raw_marks
        ]
        icons = detect_icon_candidates(
            work,
            origin=(0, 0),
            max_candidates=icon_budget,
            exclude_boxes=work_excludes,
        )
        inv = 1.0 / preview_scale
        for ic in icons:
            gx0 = x0 + ic["x"] * inv
            gy0 = y0 + ic["y"] * inv
            gx1 = x0 + ic["x2"] * inv
            gy1 = y0 + ic["y2"] * inv
            raw_marks.append(
                {
                    "kind": "icon",
                    "text": "",
                    "x": gx0,
                    "y": gy0,
                    "x2": gx1,
                    "y2": gy1,
                    "cx": round(x0 + ic["cx"] * inv, 1),
                    "cy": round(y0 + ic["cy"] * inv, 1),
                    "contrast": ic.get("contrast", 0.0),
                }
            )

    raw_marks = raw_marks[:max_marks]

    preview = work.copy()
    draw = ImageDraw.Draw(preview)

    if draw_grid:
        # Draw subtle 0.1 client-ratio grid lines that intersect this ROI.
        for step in range(1, 10):
            gx_client = fw * (step / 10.0)
            if x0 < gx_client < x1:
                px = int(round((gx_client - x0) * preview_scale))
                draw.line([(px, 0), (px, ph)], fill=(120, 210, 255), width=1)
                draw.text((px + 2, 2), f"0.{step}", fill=(120, 210, 255))
            gy_client = fh * (step / 10.0)
            if y0 < gy_client < y1:
                py = int(round((gy_client - y0) * preview_scale))
                draw.line([(0, py), (pw, py)], fill=(120, 210, 255), width=1)
                draw.text((2, py + 2), f"0.{step}", fill=(120, 210, 255))

    marks: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_marks, start=1):
        bx0 = int(round((item["x"] - x0) * preview_scale))
        by0 = int(round((item["y"] - y0) * preview_scale))
        bx1 = int(round((item["x2"] - x0) * preview_scale))
        by1 = int(round((item["y2"] - y0) * preview_scale))
        colour = (0, 230, 140) if item["kind"] == "ocr" else (255, 180, 40)
        draw.rectangle([bx0, by0, bx1, by1], outline=colour, width=2)
        tag = f"#{idx}"
        tx = max(0, min(pw - 28, bx0))
        ty = max(0, by0 - 14)
        draw.rectangle([tx, ty, tx + 26, ty + 13], fill=colour)
        draw.text((tx + 2, ty + 1), tag, fill=(10, 10, 10))
        marks.append(
            {
                "id": idx,
                "kind": item["kind"],
                "text": item["text"],
                "cx": round(item["cx"], 1),
                "cy": round(item["cy"], 1),
                "rx": round(item["cx"] / fw, 5),
                "ry": round(item["cy"] / fh, 5),
                "box": [
                    round(item["x"], 1),
                    round(item["y"], 1),
                    round(item["x2"], 1),
                    round(item["y2"], 1),
                ],
            }
        )

    fmt = "jpeg" if str(image_format).lower() in ("jpg", "jpeg") else "png"
    buf = io.BytesIO()
    if fmt == "jpeg":
        preview.save(buf, format="JPEG", quality=int(jpeg_quality), optimize=True)
    else:
        preview.save(buf, format="PNG")

    return {
        "image_bytes": buf.getvalue(),
        "format": fmt,
        "preview_size": {"width": pw, "height": ph},
        "client_size": {"width": fw, "height": fh},
        "roi": [x0, y0, x1, y1],
        "mark_count": len(marks),
        "marks": marks,
    }


def resolve_target_fast_slow(
    frame: Image.Image,
    *,
    template_store: fast_vision.TemplateStore,
    ocr_fn: Callable[..., list[dict[str, Any]]],
    template: str | None = None,
    texts: list[str] | str | None = None,
    roi: list[float] | None = None,
    relative: bool = True,
    template_threshold: float = 0.85,
    ocr_match: str = "best",
    ocr_exclude: list[str] | None = None,
    ocr_scale: float = 1.0,
    ocr_border: int = 0,
    ocr_min_score: float = 0.6,
    rec_only: bool = False,
    stats: fast_vision.PerfStats | None = fast_vision.PERF,
) -> dict[str, Any]:
    """Try System 1 (template -> fast OCR); emit a clean System 2 escalation if neither hits.

    Never performs input itself; returns a structured verdict and target point
    so callers can dry-run, guard, click, or escalate to System 2 cleanly.
    """
    fw, fh = frame.size
    tried: list[str] = []
    template_diag: dict[str, Any] | None = None
    ocr_diag: dict[str, Any] | None = None

    # Tier 1: Local OpenCV template cache (~2-10 ms)
    if template:
        tried.append("system1_template")
        t_res = template_store.match(
            template,
            frame,
            roi=roi,
            relative=relative,
            threshold=template_threshold,
            reject_ambiguous=True,
        )
        template_diag = t_res
        if t_res.get("matched"):
            return {
                "ok": True,
                "system": "system1_template",
                "reason": "matched_template",
                "needs_system2": False,
                "point": {"x": round(t_res["cx"]), "y": round(t_res["cy"])},
                "rel_point": {"rx": t_res["rx"], "ry": t_res["ry"]},
                "confidence": t_res["score"],
                "elapsed_ms": t_res["elapsed_ms"],
                "tried": tried,
                "template": t_res,
                "client_size": {"width": fw, "height": fh},
            }

    # Tier 2: Fast local OCR inside bounded ROI (~8-130 ms)
    if texts:
        tried.append("system1_ocr")
        region = screen_ops.resolve_roi(roi, fw, fh, relative=relative)
        crop, origin = screen_ops.crop_frame(frame, region)
        try:
            boxes = ocr_fn(
                crop,
                origin=origin,
                scale=ocr_scale,
                border=ocr_border,
                rec_only=rec_only,
            ) or []
        except TypeError:
            boxes = ocr_fn(
                crop,
                origin=origin,
                scale=ocr_scale,
                border=ocr_border,
            ) or []
        matches = screen_ops.match_boxes(
            boxes,
            texts,
            match=ocr_match,
            exclude=ocr_exclude,
            min_score=ocr_min_score,
        )
        ocr_diag = {
            "roi": list(region),
            "box_count": len(boxes),
            "match_count": len(matches),
            "sample_texts": [str(b.get("raw") or b.get("text") or "") for b in boxes[:10]],
        }
        if len(matches) == 1:
            hit = matches[0]
            return {
                "ok": True,
                "system": "system1_ocr",
                "reason": "matched_ocr",
                "needs_system2": False,
                "point": {"x": round(hit["cx"]), "y": round(hit["cy"])},
                "rel_point": {
                    "rx": round(hit["cx"] / fw, 5),
                    "ry": round(hit["cy"] / fh, 5),
                },
                "confidence": hit["score"],
                "matched_text": hit["text"],
                "tried": tried,
                "ocr": ocr_diag,
                "template": template_diag,
                "client_size": {"width": fw, "height": fh},
            }
        if len(matches) > 1:
            ocr_diag["reason"] = "ambiguous_ocr"
            ocr_diag["matches"] = matches[:5]

    # Tier 3: Escalate to System 2 (VLM)
    if stats is not None:
        stats.record_escalation()
    hint = (
        "System 1 did not locate the target confidently. Call inspect_bd2_for_vlm "
        "on the same ROI to visually inspect Set-of-Mark candidates, act once, "
        "and optionally call learn_bd2_template to promote this control to System 1."
    )
    return {
        "ok": False,
        "system": "system2_required",
        "reason": "escalate_to_system2",
        "needs_system2": True,
        "tried": tried,
        "template": template_diag,
        "ocr": ocr_diag,
        "escalation_hint": hint,
        "recommended_roi": list(roi) if roi is not None else None,
        "client_size": {"width": fw, "height": fh},
    }
