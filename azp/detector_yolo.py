"""Pure zero-PyTorch ONNX YOLO (YOLOv8 / YOLO11) inference core (zero Win32 / macOS I/O imports)."""
from __future__ import annotations

import ast
import json
import os
import time
from dataclasses import asdict, dataclass
from typing import Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
from PIL import Image

from . import vision

try:
    import cv2  # type: ignore
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore

try:
    import onnxruntime as ort  # type: ignore
except Exception:  # pragma: no cover
    ort = None  # type: ignore


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_MODEL_PATH = os.path.join(ROOT_DIR, "models", "azp_yolo.onnx")
DEFAULT_DATASET_DIR = os.path.join(ROOT_DIR, "yolo_dataset")

# Canonical 10-class AzurPromilia 3D open-world & minigame detection schema
DEFAULT_CLASSES: Tuple[str, ...] = (
    "chest",         # 0: ordinary / exquisite / luxury open-world chest
    "chest_locked",  # 1: purple-sealed / puzzle-locked chest
    "star_melody",   # 2: floating Star Melody (星律)
    "wumi",          # 3: Wumi collectible (乌咪)
    "ore_stone",     # 4: minable stone / dust-stone ore outcrop (尘石矿脉)
    "kibo_egg",      # 5: wild Kibo Egg (奇波蛋)
    "puzzle_prop",   # 6: Kibo puzzle prop (stump / ice crystal / dry leaves / light monolith)
    "race_ring",     # 7: Mount Race blue waypoint ring (坐骑挑战蓝标)
    "cabbage_seed",  # 8: Cabbage Chicken glowing green seed (变身菜鸡种子)
    "enemy_wild",    # 9: wild Kibo / hostile mob / Shiny Kibo
)


@dataclass
class Detection:
    cls_id: int
    label: str
    score: float
    x1: float
    y1: float
    x2: float
    y2: float
    source: str = "onnx_yolo"

    @property
    def cx(self) -> float:
        return (self.x1 + self.x2) * 0.5

    @property
    def cy(self) -> float:
        return (self.y1 + self.y2) * 0.5

    @property
    def w(self) -> float:
        return max(0.0, self.x2 - self.x1)

    @property
    def h(self) -> float:
        return max(0.0, self.y2 - self.y1)

    def to_dict(self) -> Dict[str, object]:
        d = asdict(self)
        d["cx"] = round(self.cx, 1)
        d["cy"] = round(self.cy, 1)
        d["w"] = round(self.w, 1)
        d["h"] = round(self.h, 1)
        d["err_x"] = round(self.cx - 960.0, 1)
        d["score"] = round(float(self.score), 3)
        for k in ("x1", "y1", "x2", "y2"):
            d[k] = round(float(d[k]), 1)
        return d


def is_onnxruntime_available() -> bool:
    return ort is not None


def available_providers() -> List[str]:
    if ort is None:
        return []
    return list(ort.get_available_providers())


def _preferred_providers() -> List[str]:
    avail = available_providers()
    order = ["CUDAExecutionProvider", "DmlExecutionProvider", "CPUExecutionProvider"]
    picked = [p for p in order if p in avail]
    return picked or avail


def _to_rgb_native(img: Union[str, os.PathLike[str], Image.Image, np.ndarray]) -> np.ndarray:
    """Return an un-stretched RGB uint8 array so responsive template scaling sees native aspect."""
    if isinstance(img, (str, os.PathLike)):
        with Image.open(img) as im:
            return vision.to_rgb_array(im.convert("RGB"))
    return vision.to_rgb_array(img)


def letterbox_image(
    rgb: np.ndarray,
    new_shape: Tuple[int, int] = (640, 640),
    pad_color: Tuple[int, int, int] = (114, 114, 114),
) -> Tuple[np.ndarray, float, Tuple[float, float]]:
    """Resize RGB uint8 image with aspect-preserving letterbox into NCHW float32 [0..1] tensor."""
    h, w = rgb.shape[:2]
    nh, nw = int(new_shape[0]), int(new_shape[1])
    scale = min(nw / float(w), nh / float(h))
    rw, rh = int(round(w * scale)), int(round(h * scale))
    pad_x = (nw - rw) * 0.5
    pad_y = (nh - rh) * 0.5

    if cv2 is not None:
        resized = cv2.resize(rgb, (rw, rh), interpolation=cv2.INTER_LINEAR)
    else:
        resized = np.asarray(Image.fromarray(rgb).resize((rw, rh), Image.Resampling.BILINEAR), dtype=np.uint8)

    canvas = np.full((nh, nw, 3), pad_color, dtype=np.uint8)
    left, top = int(round(pad_x - 0.1)), int(round(pad_y - 0.1))
    canvas[top : top + rh, left : left + rw] = resized
    blob = canvas.astype(np.float32) / 255.0
    blob = np.transpose(blob, (2, 0, 1))[None, ...]  # (1, 3, nh, nw)
    return np.ascontiguousarray(blob), scale, (float(left), float(top))


def _nms_numpy(boxes: np.ndarray, scores: np.ndarray, iou_thres: float) -> List[int]:
    """Pure NumPy greedy NMS on [N, 4] (x1, y1, x2, y2) boxes."""
    if len(boxes) == 0:
        return []
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    order = scores.argsort()[::-1]
    keep: List[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(x1[i], x1[rest])
        yy1 = np.maximum(y1[i], y1[rest])
        xx2 = np.minimum(x2[i], x2[rest])
        yy2 = np.minimum(y2[i], y2[rest])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        union = areas[i] + areas[rest] - inter + 1e-6
        iou = inter / union
        order = rest[iou <= iou_thres]
    return keep


def decode_yolo_output(
    raw: np.ndarray,
    orig_hw: Tuple[int, int],
    scale: float,
    pad_xy: Tuple[float, float],
    class_names: Sequence[str] = DEFAULT_CLASSES,
    conf_thres: float = 0.35,
    iou_thres: float = 0.45,
    source: str = "onnx_yolo",
) -> List[Detection]:
    """Decode Ultralytics YOLOv8/YOLO11 (or YOLOv5) ONNX raw output tensor into client-pixel Detections.

    Supports:
    - ``(1, 4 + C, N)`` (standard YOLOv8 / YOLO11 ONNX export)
    - ``(1, N, 4 + C)`` (transposed export)
    - ``(1, N, 5 + C)`` (YOLOv5 export with objectness score at index 4)
    - ``(1, N, 6)`` (end-to-end NMS-fused YOLO10 / YOLO26 export: x1, y1, x2, y2, score, cls)
    """
    arr = np.asarray(raw, dtype=np.float32)
    if arr.ndim == 3:
        arr = arr[0]
    if arr.ndim != 2 or arr.size == 0:
        return []

    oh, ow = orig_hw
    px, py = pad_xy
    n_cls = len(class_names)

    # Case 1: End-to-end NMS-fused [N, 6] => [x1, y1, x2, y2, score, cls]
    if arr.shape[1] == 6 and arr.shape[0] <= 1000:
        dets: List[Detection] = []
        for row in arr:
            sc = float(row[4])
            if sc < conf_thres:
                continue
            cid = int(round(float(row[5])))
            lbl = class_names[cid] if 0 <= cid < n_cls else f"cls_{cid}"
            x1 = max(0.0, min(float(ow), (float(row[0]) - px) / scale))
            y1 = max(0.0, min(float(oh), (float(row[1]) - py) / scale))
            x2 = max(0.0, min(float(ow), (float(row[2]) - px) / scale))
            y2 = max(0.0, min(float(oh), (float(row[3]) - py) / scale))
            dets.append(Detection(cid, lbl, sc, x1, y1, x2, y2, source=source))
        dets.sort(key=lambda d: d.score, reverse=True)
        return dets

    # Case 2: Standard [4+C, N] -> transpose to [N, 4+C]
    valid_feats = (4 + n_cls, 5 + n_cls, 84, 85)
    if arr.shape[0] in valid_feats and (arr.shape[1] not in valid_feats or arr.shape[1] > arr.shape[0]):
        preds = arr.T
    else:
        preds = arr

    cols = preds.shape[1]
    if cols < 5:
        return []

    has_obj = (cols == 5 + n_cls) or (cols == 85)
    if has_obj:
        obj = preds[:, 4:5]
        cls_scores = preds[:, 5:] * obj
    else:
        cls_scores = preds[:, 4:]

    cls_ids = np.argmax(cls_scores, axis=1)
    scores = cls_scores[np.arange(len(preds)), cls_ids]
    keep_mask = scores >= conf_thres
    if not np.any(keep_mask):
        return []

    sel = preds[keep_mask]
    cls_ids = cls_ids[keep_mask]
    scores = scores[keep_mask]

    # cx, cy, w, h -> x1, y1, x2, y2 in original image coordinates
    cx = (sel[:, 0] - px) / scale
    cy = (sel[:, 1] - py) / scale
    bw = sel[:, 2] / scale
    bh = sel[:, 3] / scale
    x1 = np.clip(cx - bw * 0.5, 0.0, float(ow))
    y1 = np.clip(cy - bh * 0.5, 0.0, float(oh))
    x2 = np.clip(cx + bw * 0.5, 0.0, float(ow))
    y2 = np.clip(cy + bh * 0.5, 0.0, float(oh))
    boxes = np.stack([x1, y1, x2, y2], axis=1)

    # Class-aware NMS
    dets_out: List[Detection] = []
    for cid in np.unique(cls_ids):
        c_idx = np.where(cls_ids == cid)[0]
        c_boxes = boxes[c_idx]
        c_scores = scores[c_idx]
        kept = _nms_numpy(c_boxes, c_scores, iou_thres=iou_thres)
        lbl = class_names[int(cid)] if 0 <= int(cid) < n_cls else f"cls_{int(cid)}"
        for ki in kept:
            b = c_boxes[ki]
            dets_out.append(
                Detection(
                    cls_id=int(cid),
                    label=lbl,
                    score=float(c_scores[ki]),
                    x1=float(b[0]),
                    y1=float(b[1]),
                    x2=float(b[2]),
                    y2=float(b[3]),
                    source=source,
                )
            )
    dets_out.sort(key=lambda d: d.score, reverse=True)
    return dets_out


def _parse_onnx_names(meta_map: Dict[str, str], sidecar_path: Optional[str] = None) -> List[str]:
    if "names" in meta_map:
        raw = meta_map["names"]
        try:
            parsed = ast.literal_eval(raw)
            if isinstance(parsed, dict):
                return [str(parsed[k]) for k in sorted(parsed.keys(), key=int)]
            if isinstance(parsed, (list, tuple)):
                return [str(x) for x in parsed]
        except Exception:
            pass
    if sidecar_path and os.path.isfile(sidecar_path):
        with open(sidecar_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [str(x) for x in data]
    return list(DEFAULT_CLASSES)


class YoloOnnxDetector:
    """Zero-PyTorch ONNXRuntime YOLOv8/YOLO11 detector for 3D open-world targets & minigames."""

    def __init__(
        self,
        model_path: str = DEFAULT_MODEL_PATH,
        conf_thres: float = 0.35,
        iou_thres: float = 0.45,
        providers: Optional[Sequence[str]] = None,
    ) -> None:
        if ort is None:
            raise RuntimeError("onnxruntime is not installed. Run: pip install onnxruntime")
        if not os.path.isfile(model_path):
            raise FileNotFoundError(
                f"ONNX YOLO weights not found at {model_path!r}. "
                "Export a trained model via `yolo export model=best.pt format=onnx imgsz=640` "
                "or run `azp.py yolo-init-dataset` to bootstrap training data."
            )
        self.model_path = os.path.abspath(model_path)
        self.conf_thres = float(conf_thres)
        self.iou_thres = float(iou_thres)
        provs = list(providers) if providers else _preferred_providers()
        self.session = ort.InferenceSession(self.model_path, providers=provs)
        self.active_providers = list(self.session.get_providers())
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        shape = inp.shape
        ih = int(shape[2]) if len(shape) >= 4 and isinstance(shape[2], int) else 640
        iw = int(shape[3]) if len(shape) >= 4 and isinstance(shape[3], int) else 640
        self.input_hw = (ih, iw)
        meta = self.session.get_modelmeta().custom_metadata_map or {}
        sidecar = os.path.splitext(self.model_path)[0] + "_classes.json"
        self.class_names = _parse_onnx_names(meta, sidecar_path=sidecar)

    def detect_rgb(
        self,
        rgb: np.ndarray,
        classes: Optional[Sequence[str]] = None,
        conf_thres: Optional[float] = None,
    ) -> Tuple[List[Detection], float]:
        t0 = time.perf_counter()
        blob, scale, pad_xy = letterbox_image(rgb, new_shape=self.input_hw)
        outs = self.session.run(None, {self.input_name: blob})
        dets = decode_yolo_output(
            outs[0],
            orig_hw=(rgb.shape[0], rgb.shape[1]),
            scale=scale,
            pad_xy=pad_xy,
            class_names=self.class_names,
            conf_thres=self.conf_thres if conf_thres is None else conf_thres,
            iou_thres=self.iou_thres,
            source="onnx_yolo",
        )
        if classes:
            wanted = set(classes)
            dets = [d for d in dets if d.label in wanted]
        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return dets, ms

    def detect(
        self,
        img: Union[str, os.PathLike[str], Image.Image, np.ndarray],
        classes: Optional[Sequence[str]] = None,
        conf_thres: Optional[float] = None,
    ) -> Dict[str, object]:
        rgb = vision.to_rgb_1080(img)
        dets, ms = self.detect_rgb(rgb, classes=classes, conf_thres=conf_thres)
        return {
            "ok": True,
            "backend": "onnx_yolo",
            "model": self.model_path,
            "providers": self.active_providers,
            "input_hw": list(self.input_hw),
            "infer_ms": ms,
            "count": len(dets),
            "detections": [d.to_dict() for d in dets],
        }

    def benchmark(
        self,
        img: Union[str, os.PathLike[str], Image.Image, np.ndarray],
        runs: int = 10,
    ) -> Dict[str, object]:
        rgb = vision.to_rgb_1080(img)
        # Warmup
        self.detect_rgb(rgb)
        times: List[float] = []
        last_count = 0
        for _ in range(max(1, runs)):
            dets, ms = self.detect_rgb(rgb)
            times.append(ms)
            last_count = len(dets)
        return {
            "ok": True,
            "model": self.model_path,
            "providers": self.active_providers,
            "input_hw": list(self.input_hw),
            "runs": len(times),
            "avg_ms": round(float(np.mean(times)), 2),
            "min_ms": round(float(np.min(times)), 2),
            "max_ms": round(float(np.max(times)), 2),
            "est_fps": round(1000.0 / max(0.1, float(np.mean(times))), 1),
            "last_count": last_count,
        }


def steer_target_dx(det: Detection, center_x: float = 960.0, gain: float = 0.28, max_dx: int = 260) -> int:
    """Convert a 3D Detection horizontal offset into a smooth relative camera yaw delta."""
    err_x = det.cx - center_x
    if abs(err_x) <= 18.0:
        return 0
    return int(max(-max_dx, min(max_dx, round(err_x * gain))))


__all__ = [
    "DEFAULT_CLASSES",
    "DEFAULT_DATASET_DIR",
    "DEFAULT_MODEL_PATH",
    "Detection",
    "ROOT_DIR",
    "YoloOnnxDetector",
    "_nms_numpy",
    "_parse_onnx_names",
    "_preferred_providers",
    "_to_rgb_native",
    "available_providers",
    "cv2",
    "decode_yolo_output",
    "is_onnxruntime_available",
    "letterbox_image",
    "ort",
    "steer_target_dx",
]
