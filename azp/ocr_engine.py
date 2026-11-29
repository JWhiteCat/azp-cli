"""Pure OCR & OpenCV template-matching engine (zero Win32 / macOS I/O imports).

Provides:
- Lazy singleton RapidOCR (CPU ONNX, zero PyTorch) on canonical or Unity-anchored ROIs.
- Cached OpenCV multi-scale template matching (TM_CCOEFF_NORMED + greedy NMS) with
  responsive aspect-ratio scaling for arbitrary viewport dimensions.
- Explicit ``reset_caches()`` helper for deterministic testing and memory cleanup.
"""
from __future__ import annotations

import os
import time
from typing import Callable, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
from PIL import Image

from . import vision
from .coords import CanvasGeometry

try:
    import cv2  # type: ignore
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore

try:
    from rapidocr_onnxruntime import RapidOCR  # type: ignore
except Exception:  # pragma: no cover
    RapidOCR = None  # type: ignore


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_TEMPLATES_DIR = os.path.join(ROOT_DIR, "templates")

_OCR_SINGLETON = None
_TPL_CACHE: Dict[str, np.ndarray] = {}


def is_cv2_available() -> bool:
    return cv2 is not None


def is_ocr_available() -> bool:
    return RapidOCR is not None


def get_ocr():
    """Return a lazy-initialized RapidOCR instance (horizontal UI mode for speed)."""
    global _OCR_SINGLETON
    if _OCR_SINGLETON is None:
        if RapidOCR is None:
            raise RuntimeError("rapidocr_onnxruntime is not installed. Run: pip install rapidocr-onnxruntime")
        _OCR_SINGLETON = RapidOCR(use_cls=False)
    return _OCR_SINGLETON


def reset_caches() -> None:
    """Reset the lazy RapidOCR singleton and template image cache."""
    global _OCR_SINGLETON
    _OCR_SINGLETON = None
    _TPL_CACHE.clear()


def _to_rgb_1080(img: Union[str, os.PathLike[str], Image.Image, np.ndarray]) -> np.ndarray:
    """Convert any image input into a canonical (1080, 1920, 3) uint8 RGB array."""
    return vision.to_rgb_1080(img)


def _to_rgb_native(img: Union[str, os.PathLike[str], Image.Image, np.ndarray]) -> np.ndarray:
    """Return an un-stretched RGB uint8 array preserving native viewport dimensions."""
    if isinstance(img, (str, os.PathLike)):
        with Image.open(img) as opened:
            return vision.to_rgb_array(opened.convert("RGB"))
    return vision.to_rgb_array(img)


def _geom_from_array(img: Union[Image.Image, np.ndarray]) -> CanvasGeometry:
    arr = vision.to_rgb_array(img)
    h, w = arr.shape[:2]
    return CanvasGeometry(width=w, height=h, rect_x=0.0, rect_y=0.0, rect_w=float(w), rect_h=float(h))


def ocr_roi(
    img: Union[str, os.PathLike[str], Image.Image, np.ndarray],
    roi: Optional[Tuple[int, int, int, int]] = None,
    min_score: float = 0.48,
    anchor: str = "stretch",
    *,
    ocr_fn: Optional[Callable[[], object]] = None,
) -> Dict[str, object]:
    """Run RapidOCR on a canonical ROI (stretched or Unity-anchored) returning 1920x1080 boxes."""
    x1, y1, x2, y2 = (0, 0, 1920, 1080) if roi is None else roi
    x1, y1 = max(0, int(x1)), max(0, int(y1))
    x2, y2 = min(1920, int(x2)), min(1080, int(y2))
    if anchor == "stretch":
        crop = _to_rgb_1080(img)[y1:y2, x1:x2]
    else:
        arr = _to_rgb_native(img)
        geom = _geom_from_array(arr)
        ax1, ay1, ax2, ay2 = geom.map_box(x1, y1, x2, y2, anchor=anchor)
        crop = arr[ay1:ay2, ax1:ax2]
        if crop.size and x2 > x1 and y2 > y1:
            crop = np.asarray(Image.fromarray(crop).resize((x2 - x1, y2 - y1), Image.Resampling.BILINEAR))
    if crop.size == 0:
        return {"ok": True, "elapsed_ms": 0.0, "items": [], "joined": ""}

    ocr = (ocr_fn if ocr_fn is not None else get_ocr)()
    t0 = time.perf_counter()
    raw, _ = ocr(crop)  # type: ignore[operator]
    ms = round((time.perf_counter() - t0) * 1000.0, 1)

    items: List[Dict[str, object]] = []
    for entry in raw or []:
        pts, text, score = entry[0], str(entry[1]).strip(), float(entry[2])
        if score < min_score or not text:
            continue
        xs = [float(p[0]) + x1 for p in pts]
        ys = [float(p[1]) + y1 for p in pts]
        bx1, by1, bx2, by2 = min(xs), min(ys), max(xs), max(ys)
        items.append(
            {
                "text": text,
                "score": round(score, 3),
                "box": [round(bx1, 1), round(by1, 1), round(bx2, 1), round(by2, 1)],
                "center": [round((bx1 + bx2) * 0.5, 1), round((by1 + by2) * 0.5, 1)],
            }
        )
    items.sort(key=lambda it: (it["box"][1], it["box"][0]))  # type: ignore[index]
    return {
        "ok": True,
        "elapsed_ms": ms,
        "roi": [x1, y1, x2, y2],
        "items": items,
        "joined": " | ".join(str(it["text"]) for it in items),
    }


def load_template(name_or_path: str, templates_dir: str = DEFAULT_TEMPLATES_DIR) -> np.ndarray:
    """Load an RGB template image by basename (inside templates/) or explicit path."""
    path = name_or_path
    if not os.path.isfile(path):
        cand = os.path.join(templates_dir, name_or_path)
        if not cand.lower().endswith(".png") and not os.path.isfile(cand):
            cand += ".png"
        path = cand
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Template not found: {name_or_path!r} (checked {path})")
    key = os.path.abspath(path)
    if key not in _TPL_CACHE:
        with Image.open(key) as opened:
            _TPL_CACHE[key] = np.asarray(opened.convert("RGB"), dtype=np.uint8)
    return _TPL_CACHE[key]


def list_templates(templates_dir: str = DEFAULT_TEMPLATES_DIR) -> List[str]:
    if not os.path.isdir(templates_dir):
        return []
    return sorted(f[:-4] for f in os.listdir(templates_dir) if f.lower().endswith(".png"))


def match_template(
    img: Union[str, os.PathLike[str], Image.Image, np.ndarray],
    template: Union[str, np.ndarray],
    roi: Optional[Tuple[int, int, int, int]] = None,
    threshold: float = 0.74,
    scales: Sequence[float] = (1.0,),
    nms_dist: float = 28.0,
    max_results: int = 20,
    templates_dir: str = DEFAULT_TEMPLATES_DIR,
) -> List[Dict[str, object]]:
    """Multi-scale OpenCV TM_CCOEFF_NORMED template matcher with aspect-scaled sizing and greedy NMS."""
    if cv2 is None:
        raise RuntimeError("opencv-python is not installed. Run: pip install opencv-python-headless")
    native = _to_rgb_native(img)
    geom = _geom_from_array(native)
    arr = _to_rgb_1080(native)
    tpl_base = load_template(template, templates_dir=templates_dir) if isinstance(template, str) else template
    x1, y1, x2, y2 = (0, 0, 1920, 1080) if roi is None else roi
    x1, y1 = max(0, int(x1)), max(0, int(y1))
    x2, y2 = min(1920, int(x2)), min(1080, int(y2))
    sub = arr[y1:y2, x1:x2]
    sh, sw = sub.shape[:2]

    candidates: List[Tuple[float, float, float, int, int, float]] = []
    scale_x = geom.ui_scale * 1920.0 / geom.width
    scale_y = geom.ui_scale * 1080.0 / geom.height
    for sc in scales:
        th = max(6, int(round(tpl_base.shape[0] * sc * scale_y)))
        tw = max(6, int(round(tpl_base.shape[1] * sc * scale_x)))
        if th >= sh or tw >= sw:
            continue
        tpl = tpl_base if tpl_base.shape[:2] == (th, tw) else cv2.resize(tpl_base, (tw, th), interpolation=cv2.INTER_AREA)
        res = cv2.matchTemplate(sub, tpl, cv2.TM_CCOEFF_NORMED)
        ys, xs = np.where(res >= threshold)
        if len(xs) == 0:
            continue
        vals = res[ys, xs]
        # Keep top raw peaks per scale to avoid huge sorting cost on flat regions
        if len(vals) > 250:
            top_idx = np.argpartition(vals, -250)[-250:]
            xs, ys, vals = xs[top_idx], ys[top_idx], vals[top_idx]
        for px, py, val in zip(xs, ys, vals):
            cx = x1 + float(px) + tw * 0.5
            cy = y1 + float(py) + th * 0.5
            candidates.append((float(val), cx, cy, tw, th, float(sc)))

    candidates.sort(key=lambda c: c[0], reverse=True)
    kept: List[Dict[str, object]] = []
    nms_d2 = float(nms_dist) ** 2
    for score, cx, cy, tw, th, sc in candidates:
        if any((cx - float(k["x"])) ** 2 + (cy - float(k["y"])) ** 2 < nms_d2 for k in kept):
            continue
        kept.append(
            {
                "x": round(cx, 1),
                "y": round(cy, 1),
                "w": tw,
                "h": th,
                "box": [round(cx - tw * 0.5, 1), round(cy - th * 0.5, 1), round(cx + tw * 0.5, 1), round(cy + th * 0.5, 1)],
                "score": round(score, 3),
                "scale": round(sc, 2),
            }
        )
        if len(kept) >= max_results:
            break
    return kept


__all__ = [
    "DEFAULT_TEMPLATES_DIR",
    "ROOT_DIR",
    "RapidOCR",
    "_OCR_SINGLETON",
    "_TPL_CACHE",
    "_geom_from_array",
    "_to_rgb_1080",
    "_to_rgb_native",
    "cv2",
    "get_ocr",
    "is_cv2_available",
    "is_ocr_available",
    "list_templates",
    "load_template",
    "match_template",
    "ocr_roi",
    "reset_caches",
]
