"""Pure classical CV minigame detectors and shared HybridDetector base (zero Win32 / macOS I/O imports)."""
from __future__ import annotations

import os
import time
from typing import Callable, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
from PIL import Image

from . import vision
from ._compat import ndimage
from .detector_yolo import (
    DEFAULT_CLASSES,
    DEFAULT_MODEL_PATH,
    Detection,
    YoloOnnxDetector,
    _to_rgb_native,
    available_providers,
    is_onnxruntime_available,
)
from .ocr_engine import DEFAULT_TEMPLATES_DIR, is_cv2_available
from .screen_semantics import detect_floating_markers


def detect_race_rings_cv(rgb: np.ndarray, roi: Tuple[int, int, int, int] = (80, 130, 1840, 780)) -> List[Detection]:
    """Upgraded classical CV detector for 坐骑挑战 blue waypoint rings with anti-crystal-mountain filtering.

    Requires BOTH:
    - Compact electric-blue circular ring pixels (rejects huge blue crystal walls via aspect/area bounds).
    - Bright white inner diamond core inside the ring bounding box (crystal facets lack a centered white core).
    """
    x1, y1, x2, y2 = roi
    sub_full = rgb[y1:y2, x1:x2]
    a = sub_full[::2, ::2].astype(np.int16)
    b_mask = (
        (a[:, :, 2] > 210)
        & (a[:, :, 0] < 90)
        & (a[:, :, 1] > 110)
        & (a[:, :, 1] < 218)
        & ((a[:, :, 2] - a[:, :, 0]) > 135)
    )
    if int(b_mask.sum()) < 8:
        return []
    lbl, n = ndimage.label(ndimage.binary_dilation(b_mask, iterations=1))
    dets: List[Detection] = []
    cls_id = DEFAULT_CLASSES.index("race_ring")
    for idx in range(1, n + 1):
        comp = (lbl == idx) & b_mask
        cnt = int(comp.sum())
        if cnt < 10 or cnt > 300:
            continue
        ys, xs = np.where(comp)
        bw = int(xs.max() - xs.min()) + 1
        bh = int(ys.max() - ys.min()) + 1
        if bw < 5 or bh < 5 or bw > 34 or bh > 34:
            continue
        aspect = bw / float(bh)
        if aspect < 0.55 or aspect > 1.85:
            continue
        fill = cnt / float(bw * bh)
        if fill < 0.18:
            continue

        # Check for bright white inner diamond core in full-res crop
        fx1, fy1 = int(xs.min()) * 2, int(ys.min()) * 2
        fx2, fy2 = min(sub_full.shape[1], int(xs.max() + 1) * 2), min(sub_full.shape[0], int(ys.max() + 1) * 2)
        patch = sub_full[fy1:fy2, fx1:fx2]
        white_core = int(((patch[:, :, 0] > 218) & (patch[:, :, 1] > 225) & (patch[:, :, 2] > 230)).sum())
        if white_core < 8:
            continue

        # Score favors compact rings with clear white core near central elevation
        score = min(0.95, 0.55 + min(0.25, white_core / 120.0) + min(0.15, cnt / 220.0))
        dets.append(
            Detection(
                cls_id=cls_id,
                label="race_ring",
                score=score,
                x1=float(x1 + fx1),
                y1=float(y1 + fy1),
                x2=float(x1 + fx2),
                y2=float(y1 + fy2),
                source="cv_race_v2",
            )
        )
    dets.sort(key=lambda d: d.score, reverse=True)
    return dets


def detect_cabbage_seeds_cv(rgb: np.ndarray, roi: Tuple[int, int, int, int] = (140, 140, 1780, 880)) -> List[Detection]:
    """Classical CV detector for 变身菜鸡 collectible seeds (supports BOTH R-sonar blue badges AND glowing green seeds).

    - Priority 1: Crisp circular electric-blue R-sonar target badges (~30x30px with bright white star core).
    - Priority 2: Glowing neon-lime floating seed sprouts, with full-screen center exclusion around the
      player's own helicopter cabbage head so it never self-locks.
    """
    x1, y1, x2, y2 = roi
    sub = rgb[y1:y2, x1:x2]
    a = sub[::2, ::2].astype(np.int16)
    cls_id = DEFAULT_CLASSES.index("cabbage_seed")
    dets: List[Detection] = []

    # 1. Blue R-sonar circular target badges (night-sky & quest-flower proof across 1080p PC & 720p CloudShell)
    blue = (a[:, :, 2] > 185) & (a[:, :, 1] > 110) & (a[:, :, 0] < 78) & ((a[:, :, 2] - a[:, :, 0]) > 110)
    if int(blue.sum()) >= 20:
        lbl, n = ndimage.label(ndimage.binary_dilation(blue, iterations=1))
        for idx in range(1, n + 1):
            comp = (lbl == idx) & blue
            cnt = int(comp.sum())
            if cnt < 22 or cnt > 420:
                continue
            ys, xs = np.where(comp)
            bw = (int(xs.max() - xs.min()) + 1) * 2
            bh = (int(ys.max() - ys.min()) + 1) * 2
            if not (18 <= bw <= 62 and 18 <= bh <= 62) or abs(bw - bh) > 20:
                continue
            fx1, fy1 = int(xs.min()) * 2, int(ys.min()) * 2
            fx2, fy2 = min(sub.shape[1], (int(xs.max()) + 1) * 2), min(sub.shape[0], (int(ys.max()) + 1) * 2)
            patch = sub[fy1:fy2, fx1:fx2]
            white = int(((patch[:, :, 0] > 180) & (patch[:, :, 1] > 195) & (patch[:, :, 2] > 205)).sum())
            if white < 10:
                continue
            score = min(0.97, 0.72 + min(0.24, white / 200.0))
            dets.append(
                Detection(
                    cls_id=cls_id,
                    label="cabbage_seed",
                    score=score,
                    x1=float(x1 + fx1),
                    y1=float(y1 + fy1),
                    x2=float(x1 + fx2),
                    y2=float(y1 + fy2),
                    source="cv_cabbage_badge",
                )
            )

    if dets:
        dets.sort(key=lambda d: d.score, reverse=True)
        return dets

    # 2. Fallback between R-sonar pings: bright glowing neon-lime floating seed sprouts
    # Exclude the player's own helicopter cabbage chicken in ROI-relative center band
    glow = (
        (a[:, :, 1] > 228)
        & (a[:, :, 0] > 140)
        & (a[:, :, 0] < 245)
        & (a[:, :, 2] < 155)
        & ((a[:, :, 1] - a[:, :, 2]) > 90)
    )
    if int(glow.sum()) >= 10:
        lbl, n = ndimage.label(ndimage.binary_dilation(glow, iterations=1))
        rcx = (x2 - x1) * 0.5
        rcy = (y2 - y1) * 0.52
        for idx in range(1, n + 1):
            comp = (lbl == idx) & glow
            cnt = int(comp.sum())
            if cnt < 10 or cnt > 900:
                continue
            ys, xs = np.where(comp)
            cx_r = float(xs.mean()) * 2.0
            cy_r = float(ys.mean()) * 2.0
            # Exclude player's own green cabbage crown around center of viewport
            if abs(cx_r - rcx) < 170.0 and abs(cy_r - rcy) < 150.0:
                continue
            fx1, fy1 = int(xs.min()) * 2, int(ys.min()) * 2
            fx2, fy2 = min(sub.shape[1], (int(xs.max()) + 1) * 2), min(sub.shape[0], (int(ys.max()) + 1) * 2)
            score = min(0.88, 0.55 + min(0.30, cnt / 200.0))
            dets.append(
                Detection(
                    cls_id=cls_id,
                    label="cabbage_seed",
                    score=score,
                    x1=float(x1 + fx1),
                    y1=float(y1 + fy1),
                    x2=float(x1 + fx2),
                    y2=float(y1 + fy2),
                    source="cv_cabbage_glow",
                )
            )
    dets.sort(key=lambda d: d.score, reverse=True)
    return dets


class HybridDetector:
    """Unified 3D detector: runs ONNX YOLO when weights exist, otherwise uses template + upgraded CV fallback."""

    def __init__(
        self,
        model_path: Optional[str] = DEFAULT_MODEL_PATH,
        conf_thres: float = 0.35,
        iou_thres: float = 0.45,
        templates_dir: str = DEFAULT_TEMPLATES_DIR,
        *,
        yolo_cls: Optional[Callable[..., YoloOnnxDetector]] = None,
        is_ort_available_fn: Callable[[], bool] = is_onnxruntime_available,
        ocr_module: object = None,
    ) -> None:
        self.model_path = model_path
        self.conf_thres = float(conf_thres)
        self.iou_thres = float(iou_thres)
        self.templates_dir = templates_dir
        self._ocr_module = ocr_module
        self.yolo: Optional[YoloOnnxDetector] = None
        yolo_factory = yolo_cls if yolo_cls is not None else YoloOnnxDetector
        if model_path and os.path.isfile(model_path) and is_ort_available_fn():
            self.yolo = yolo_factory(model_path=model_path, conf_thres=conf_thres, iou_thres=iou_thres)

    @property
    def backend_name(self) -> str:
        return "onnx_yolo" if self.yolo is not None else "hybrid_cv_template"

    def detect_rgb(
        self,
        rgb: np.ndarray,
        classes: Optional[Sequence[str]] = None,
        use_ocr: bool = False,
    ) -> Tuple[List[Detection], float]:
        if self.yolo is not None:
            return self.yolo.detect_rgb(vision.to_rgb_1080(rgb), classes=classes)

        t0 = time.perf_counter()
        wanted = set(classes) if classes else set(DEFAULT_CLASSES)
        dets: List[Detection] = []

        # 1. Floating HUD reward markers via Part-1 templates (chest / wumi / kibo_egg)
        tpl_kinds = []
        if "chest" in wanted:
            tpl_kinds.append("chest")
        if "wumi" in wanted:
            tpl_kinds.append("wumi")
        if "kibo_egg" in wanted:
            tpl_kinds.append("egg")
        is_cv2_fn = getattr(self._ocr_module, "is_cv2_available", is_cv2_available)
        markers_fn = getattr(self._ocr_module, "detect_floating_markers", detect_floating_markers)
        if tpl_kinds and is_cv2_fn():
            markers = markers_fn(
                rgb,
                kinds=tpl_kinds,
                use_ocr=use_ocr,
                threshold=max(0.74, self.conf_thres),
                templates_dir=self.templates_dir,
            )
            kind_to_cls = {"chest": "chest", "wumi": "wumi", "egg": "kibo_egg"}
            for m in markers:
                lbl = kind_to_cls.get(str(m["kind"]), str(m["kind"]))
                cid = DEFAULT_CLASSES.index(lbl) if lbl in DEFAULT_CLASSES else 0
                bx1, by1, bx2, by2 = m["box"]  # type: ignore[misc]
                dets.append(
                    Detection(cid, lbl, float(m["score"]), float(bx1), float(by1), float(bx2), float(by2), source="template_hud")
                )

        # 2. Minigame 3D targets (race_ring & cabbage_seed) operate in 1920x1080 space
        if "race_ring" in wanted or "cabbage_seed" in wanted:
            rgb_1080 = vision.to_rgb_1080(rgb)
            if "race_ring" in wanted:
                dets.extend(detect_race_rings_cv(rgb_1080))
            if "cabbage_seed" in wanted:
                dets.extend(detect_cabbage_seeds_cv(rgb_1080))

        dets.sort(key=lambda d: d.score, reverse=True)
        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return dets, ms

    def detect(
        self,
        img: Union[str, os.PathLike[str], Image.Image, np.ndarray],
        classes: Optional[Sequence[str]] = None,
        use_ocr: bool = False,
    ) -> Dict[str, object]:
        rgb = _to_rgb_native(img)
        dets, ms = self.detect_rgb(rgb, classes=classes, use_ocr=use_ocr)
        return {
            "ok": True,
            "backend": self.backend_name,
            "model_loaded": self.yolo is not None,
            "model_path": self.model_path,
            "ort_providers": available_providers(),
            "infer_ms": ms,
            "count": len(dets),
            "detections": [d.to_dict() for d in dets],
        }


__all__ = [
    "HybridDetector",
    "detect_cabbage_seeds_cv",
    "detect_race_rings_cv",
]
