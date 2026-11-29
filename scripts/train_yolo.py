"""Train YOLO11n on Azur Promilia (蓝色星原) 10-class dataset and export zero-PyTorch ONNX model.

Run using the isolated Python 3.12 training environment:
    .venv-train\\Scripts\\python.exe scripts/train_yolo.py

On macOS, the same script supports Apple Silicon training:
    .venv-train/bin/python scripts/train_yolo.py --device mps

Outputs:
    - models/azp_yolo.onnx          (fixed 1x3x640x640 NCHW float32 [0..1] -> [1, 4+10, N])
    - models/azp_yolo_metrics.json  (mAP50, mAP50-95, precision, recall, per-class AP, ONNX info)
    - yolo_dataset/_qc/preds/       (visual ONNXRuntime prediction overlays on validation frames)
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT_DIR = Path(__file__).resolve().parent.parent

# Must stay 100% identical to azp.detector.DEFAULT_CLASSES
DEFAULT_CLASSES: Tuple[str, ...] = (
    "chest",         # 0
    "chest_locked",  # 1
    "star_melody",   # 2
    "wumi",          # 3
    "ore_stone",     # 4
    "kibo_egg",      # 5
    "puzzle_prop",   # 6
    "race_ring",     # 7
    "cabbage_seed",  # 8
    "enemy_wild",    # 9
)

DEFAULT_DATA_YAML = ROOT_DIR / "yolo_dataset" / "data.yaml"
DEFAULT_PRETRAINED = ROOT_DIR / "models" / "pretrained" / "yolo11n.pt"
DEFAULT_OUT_ONNX = ROOT_DIR / "models" / "azp_yolo.onnx"
DEFAULT_OUT_METRICS = ROOT_DIR / "models" / "azp_yolo_metrics.json"
DEFAULT_PREDS_DIR = ROOT_DIR / "yolo_dataset" / "_qc" / "preds"
DEFAULT_RUNS_DIR = ROOT_DIR / "runs" / "detect"

CLASS_COLORS: Tuple[Tuple[int, int, int], ...] = (
    (255, 200, 30),   # 0: chest (gold)
    (220, 80, 255),   # 1: chest_locked (purple)
    (255, 240, 120),  # 2: star_melody (bright yellow)
    (80, 230, 110),   # 3: wumi (green)
    (180, 190, 205),  # 4: ore_stone (silver-grey)
    (255, 145, 70),   # 5: kibo_egg (orange)
    (90, 220, 255),   # 6: puzzle_prop (cyan)
    (50, 145, 255),   # 7: race_ring (electric blue)
    (165, 255, 50),   # 8: cabbage_seed (neon lime)
    (255, 65, 75),    # 9: enemy_wild (crimson)
)


def _count_split(dataset_root: Path, split: str) -> Tuple[int, Dict[int, int], int]:
    """Return (image_count, per_class_gt_counts, empty_negative_count) for a dataset split."""
    img_dir = dataset_root / "images" / split
    lbl_dir = dataset_root / "labels" / split
    img_count = 0
    neg_count = 0
    per_cls: Dict[int, int] = {}
    if not img_dir.is_dir():
        return 0, per_cls, 0
    for p in sorted(img_dir.iterdir()):
        if p.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            continue
        img_count += 1
        lp = lbl_dir / f"{p.stem}.txt"
        boxes = 0
        if lp.is_file():
            for line in lp.read_text(encoding="utf-8").splitlines():
                parts = line.strip().split()
                if len(parts) >= 5:
                    cid = int(parts[0])
                    per_cls[cid] = per_cls.get(cid, 0) + 1
                    boxes += 1
        if boxes == 0:
            neg_count += 1
    return img_count, per_cls, neg_count


def _load_gt_boxes(label_path: Path, width: int, height: int) -> List[Tuple[int, float, float, float, float]]:
    out: List[Tuple[int, float, float, float, float]] = []
    if not label_path.is_file():
        return out
    for line in label_path.read_text(encoding="utf-8").splitlines():
        parts = line.strip().split()
        if len(parts) < 5:
            continue
        cid = int(parts[0])
        cx, cy, bw, bh = (float(x) for x in parts[1:5])
        x1 = max(0.0, (cx - bw * 0.5) * width)
        y1 = max(0.0, (cy - bh * 0.5) * height)
        x2 = min(float(width), (cx + bw * 0.5) * width)
        y2 = min(float(height), (cy + bh * 0.5) * height)
        out.append((cid, x1, y1, x2, y2))
    return out


def _parse_onnx_names(meta_map: Dict[str, str]) -> List[str]:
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
    return list(DEFAULT_CLASSES)


def _letterbox_image(
    rgb: np.ndarray,
    new_shape: Tuple[int, int] = (640, 640),
    pad_color: Tuple[int, int, int] = (114, 114, 114),
) -> Tuple[np.ndarray, float, Tuple[float, float]]:
    """Exact match to azp.detector.letterbox_image (NCHW float32 [0..1])."""
    h, w = rgb.shape[:2]
    nh, nw = int(new_shape[0]), int(new_shape[1])
    scale = min(nw / float(w), nh / float(h))
    rw, rh = int(round(w * scale)), int(round(h * scale))
    pad_x = (nw - rw) * 0.5
    pad_y = (nh - rh) * 0.5
    resized = cv2.resize(rgb, (rw, rh), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((nh, nw, 3), pad_color, dtype=np.uint8)
    left, top = int(round(pad_x - 0.1)), int(round(pad_y - 0.1))
    canvas[top : top + rh, left : left + rw] = resized
    blob = canvas.astype(np.float32) / 255.0
    blob = np.transpose(blob, (2, 0, 1))[None, ...]
    return np.ascontiguousarray(blob), scale, (float(left), float(top))


def _nms_numpy(boxes: np.ndarray, scores: np.ndarray, iou_thres: float) -> List[int]:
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


def _decode_yolo_output(
    raw: np.ndarray,
    orig_hw: Tuple[int, int],
    scale: float,
    pad_xy: Tuple[float, float],
    class_names: Sequence[str],
    conf_thres: float = 0.25,
    iou_thres: float = 0.45,
) -> List[Dict[str, object]]:
    """Exact match to azp.detector.decode_yolo_output for [1, 4+C, N] Ultralytics ONNX."""
    arr = np.asarray(raw, dtype=np.float32)
    if arr.ndim == 3:
        arr = arr[0]
    if arr.ndim != 2 or arr.size == 0:
        return []
    oh, ow = orig_hw
    px, py = pad_xy
    n_cls = len(class_names)
    valid_feats = (4 + n_cls, 5 + n_cls, 84, 85)
    preds = arr.T if (arr.shape[0] in valid_feats and (arr.shape[1] not in valid_feats or arr.shape[1] > arr.shape[0])) else arr
    if preds.shape[1] < 5:
        return []
    cls_scores = preds[:, 4:]
    cls_ids = np.argmax(cls_scores, axis=1)
    scores = cls_scores[np.arange(len(preds)), cls_ids]
    keep_mask = scores >= conf_thres
    if not np.any(keep_mask):
        return []
    sel = preds[keep_mask]
    cls_ids = cls_ids[keep_mask]
    scores = scores[keep_mask]
    cx = (sel[:, 0] - px) / scale
    cy = (sel[:, 1] - py) / scale
    bw = sel[:, 2] / scale
    bh = sel[:, 3] / scale
    x1 = np.clip(cx - bw * 0.5, 0.0, float(ow))
    y1 = np.clip(cy - bh * 0.5, 0.0, float(oh))
    x2 = np.clip(cx + bw * 0.5, 0.0, float(ow))
    y2 = np.clip(cy + bh * 0.5, 0.0, float(oh))
    boxes = np.stack([x1, y1, x2, y2], axis=1)
    dets: List[Dict[str, object]] = []
    for cid in np.unique(cls_ids):
        c_idx = np.where(cls_ids == cid)[0]
        c_boxes = boxes[c_idx]
        c_scores = scores[c_idx]
        kept = _nms_numpy(c_boxes, c_scores, iou_thres=iou_thres)
        lbl = class_names[int(cid)] if 0 <= int(cid) < n_cls else f"cls_{int(cid)}"
        for ki in kept:
            b = c_boxes[ki]
            dets.append(
                {
                    "cls_id": int(cid),
                    "label": lbl,
                    "score": round(float(c_scores[ki]), 3),
                    "x1": round(float(b[0]), 1),
                    "y1": round(float(b[1]), 1),
                    "x2": round(float(b[2]), 1),
                    "y2": round(float(b[3]), 1),
                }
            )
    dets.sort(key=lambda d: float(d["score"]), reverse=True)
    return dets


def render_val_predictions(
    onnx_path: Path,
    dataset_root: Path,
    out_dir: Path,
    conf_thres: float = 0.25,
    iou_thres: float = 0.45,
) -> Dict[str, object]:
    """Run zero-PyTorch ONNXRuntime inference on all val images and save visual overlays."""
    import onnxruntime as ort

    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.jpg"):
        old.unlink()
    for old in out_dir.glob("*.png"):
        old.unlink()

    session = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    inp = session.get_inputs()[0]
    input_name = inp.name
    ih = int(inp.shape[2]) if len(inp.shape) >= 4 and isinstance(inp.shape[2], int) else 640
    iw = int(inp.shape[3]) if len(inp.shape) >= 4 and isinstance(inp.shape[3], int) else 640
    class_names = _parse_onnx_names(session.get_modelmeta().custom_metadata_map or {})

    img_dir = dataset_root / "images" / "val"
    lbl_dir = dataset_root / "labels" / "val"
    font = ImageFont.load_default()

    records: List[Dict[str, object]] = []
    neg_frames = 0
    neg_fp_frames = 0
    neg_fp_boxes = 0
    total_preds = 0
    total_gt = 0

    for img_path in sorted(img_dir.iterdir()):
        if img_path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            continue
        im = Image.open(img_path).convert("RGB")
        w, h = im.size
        rgb = np.asarray(im, dtype=np.uint8)
        t0 = time.perf_counter()
        blob, scale, pad_xy = _letterbox_image(rgb, new_shape=(ih, iw))
        raw = session.run(None, {input_name: blob})[0]
        preds = _decode_yolo_output(
            raw,
            orig_hw=(h, w),
            scale=scale,
            pad_xy=pad_xy,
            class_names=class_names,
            conf_thres=conf_thres,
            iou_thres=iou_thres,
        )
        infer_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        gt_boxes = _load_gt_boxes(lbl_dir / f"{img_path.stem}.txt", w, h)

        total_gt += len(gt_boxes)
        total_preds += len(preds)
        if len(gt_boxes) == 0:
            neg_frames += 1
            if len(preds) > 0:
                neg_fp_frames += 1
                neg_fp_boxes += len(preds)

        canvas = im.copy()
        dr = ImageDraw.Draw(canvas)

        # Draw ground-truth boxes in crisp lime-green thin outline (label below box)
        for cid, gx1, gy1, gx2, gy2 in gt_boxes:
            cname = class_names[cid] if 0 <= cid < len(class_names) else f"cls_{cid}"
            dr.rectangle([gx1, gy1, gx2, gy2], outline=(40, 240, 80), width=2)
            tag = f"GT:{cid}:{cname}"
            ty = min(h - 16, gy2 + 2)
            dr.rectangle([gx1, ty, gx1 + len(tag) * 6 + 6, ty + 13], fill=(15, 70, 25))
            dr.text((gx1 + 3, ty + 1), tag, fill=(210, 255, 210), font=font)

        # Draw ONNX predictions in bold per-class color (label above box)
        for d in preds:
            cid = int(d["cls_id"])
            color = CLASS_COLORS[cid % len(CLASS_COLORS)]
            dx1, dy1, dx2, dy2 = float(d["x1"]), float(d["y1"]), float(d["x2"]), float(d["y2"])
            dr.rectangle([dx1, dy1, dx2, dy2], outline=color, width=3)
            tag = f"P:{cid}:{d['label']} {float(d['score']):.2f}"
            ty = max(24, dy1 - 16)
            dr.rectangle([dx1, ty, dx1 + len(tag) * 6 + 8, ty + 15], fill=(20, 20, 28))
            dr.text((dx1 + 4, ty + 2), tag, fill=color, font=font)

        # Top status banner
        banner = (
            f"{img_path.name}  |  GT: {len(gt_boxes)} (green)  |  ONNX Pred@{conf_thres:.2f}: {len(preds)} (bold)  "
            f"|  {infer_ms:.1f} ms"
        )
        dr.rectangle([0, 0, w, 24], fill=(16, 18, 24))
        dr.text((10, 6), banner, fill=(240, 244, 248), font=font)

        out_img = out_dir / f"{img_path.stem}.jpg"
        canvas.save(out_img, format="JPEG", quality=88)
        records.append(
            {
                "image": img_path.name,
                "overlay": str(out_img),
                "gt_count": len(gt_boxes),
                "pred_count": len(preds),
                "infer_ms": infer_ms,
                "predictions": preds,
            }
        )

    summary = {
        "onnx_model": str(onnx_path),
        "conf_thres": conf_thres,
        "iou_thres": iou_thres,
        "val_images": len(records),
        "total_gt_boxes": total_gt,
        "total_pred_boxes": total_preds,
        "negative_val_images": neg_frames,
        "negative_fp_images": neg_fp_frames,
        "negative_fp_boxes": neg_fp_boxes,
        "images": records,
    }
    (out_dir / "preds_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return summary


def verify_onnx_compatibility(onnx_path: Path, expected_classes: Sequence[str], imgsz: int) -> Dict[str, object]:
    """Verify ONNXRuntime load, input/output shapes, and class metadata compatibility with azp/detector.py."""
    import onnxruntime as ort

    session = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    inp = session.get_inputs()[0]
    out = session.get_outputs()[0]
    dummy = np.zeros((1, 3, imgsz, imgsz), dtype=np.float32)
    t0 = time.perf_counter()
    raw = session.run(None, {inp.name: dummy})[0]
    infer_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    expected_ch = 4 + len(expected_classes)
    shape = list(raw.shape)
    if len(shape) != 3 or shape[0] != 1 or shape[1] != expected_ch:
        raise RuntimeError(
            f"Unexpected ONNX output tensor shape {shape}; expected [1, {expected_ch}, N] for {len(expected_classes)} classes."
        )
    class_names = _parse_onnx_names(session.get_modelmeta().custom_metadata_map or {})
    if list(class_names) != list(expected_classes):
        raise RuntimeError(
            f"ONNX metadata class names mismatch: got {class_names}, expected {list(expected_classes)}"
        )
    blob, scale, pad_xy = _letterbox_image(np.zeros((1080, 1920, 3), dtype=np.uint8), new_shape=(imgsz, imgsz))
    dets = _decode_yolo_output(
        session.run(None, {inp.name: blob})[0],
        orig_hw=(1080, 1920),
        scale=scale,
        pad_xy=pad_xy,
        class_names=class_names,
    )
    return {
        "ok": True,
        "providers": list(session.get_providers()),
        "input_name": inp.name,
        "input_shape": [int(x) if isinstance(x, int) else str(x) for x in inp.shape],
        "output_name": out.name,
        "output_shape": shape,
        "class_names": list(class_names),
        "dummy_infer_ms": infer_ms,
        "dummy_dets": len(dets),
    }


def _safe_float(val: object) -> Optional[float]:
    try:
        f = float(val)  # type: ignore[arg-type]
        if np.isnan(f) or np.isinf(f):
            return None
        return round(f, 5)
    except Exception:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Train YOLO11n on Azur Promilia dataset and export ONNX.")
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA_YAML, help="Path to yolo_dataset/data.yaml")
    parser.add_argument("--model", type=str, default=str(DEFAULT_PRETRAINED), help="Base pretrained .pt weights")
    parser.add_argument("--imgsz", type=int, default=640, help="Square training/export image size")
    parser.add_argument("--epochs", type=int, default=60, help="Number of training epochs")
    parser.add_argument("--batch", type=int, default=16, help="Batch size")
    parser.add_argument("--patience", type=int, default=20, help="Early stopping patience")
    parser.add_argument("--close-mosaic", type=int, default=10, help="Disable mosaic for final N epochs")
    parser.add_argument("--workers", type=int, default=4, help="DataLoader workers")
    parser.add_argument("--device", type=str, default="cpu", help="Training device: cpu, mps (Apple Silicon), or CUDA index")
    parser.add_argument("--seed", type=int, default=42, help="Random seed")
    parser.add_argument("--cache", action=argparse.BooleanOptionalAction, default=True, help="Cache images in RAM")
    parser.add_argument("--project", type=Path, default=DEFAULT_RUNS_DIR, help="Ultralytics output project dir")
    parser.add_argument("--name", type=str, default="azp_yolo11n", help="Run name under --project")
    parser.add_argument("--opset", type=int, default=17, help="ONNX opset version")
    parser.add_argument("--out-onnx", type=Path, default=DEFAULT_OUT_ONNX, help="Final exported ONNX path")
    parser.add_argument("--out-metrics", type=Path, default=DEFAULT_OUT_METRICS, help="Metrics JSON output path")
    parser.add_argument("--render-preds", type=Path, default=DEFAULT_PREDS_DIR, help="Val prediction overlays dir")
    parser.add_argument("--pred-conf", type=float, default=0.25, help="Confidence threshold for val overlay rendering")
    parser.add_argument("--skip-train", type=Path, default=None, help="Skip training and export/evaluate existing best.pt")
    parser.add_argument("--verify-azp-bench", action="store_true", help="Run main Python `azp.py yolo-bench` after export")
    parser.add_argument("--bench-python", type=str, default=sys.executable if sys.platform == "darwin" else "python", help="Main Python executable for yolo-bench")
    parser.add_argument("--bench-frame", type=Path, default=None, help="Optional frame passed to `azp.py yolo-bench`")
    args = parser.parse_args()

    data_yaml = args.data.resolve()
    if not data_yaml.is_file():
        raise FileNotFoundError(f"Dataset YAML not found: {data_yaml}")
    dataset_root = data_yaml.parent

    train_cnt, train_per_cls, train_neg = _count_split(dataset_root, "train")
    val_cnt, val_per_cls, val_neg = _count_split(dataset_root, "val")
    print(
        f"[train_yolo] Dataset: {dataset_root} | train={train_cnt} (neg={train_neg}) | "
        f"val={val_cnt} (neg={val_neg})",
        flush=True,
    )
    if train_cnt == 0 or val_cnt == 0:
        raise RuntimeError(f"Dataset split is empty (train={train_cnt}, val={val_cnt}).")

    from ultralytics import YOLO  # Imported late so --help works even outside .venv-train

    t_start = time.perf_counter()
    if args.skip_train is not None:
        best_pt = args.skip_train.resolve()
        if not best_pt.is_file():
            raise FileNotFoundError(f"--skip-train weights not found: {best_pt}")
        run_dir = best_pt.parent.parent
        train_sec = 0.0
    else:
        base_model = args.model
        if not Path(base_model).is_file() and Path(base_model).name == "yolo11n.pt":
            # Fall back to Ultralytics auto-download if pretrained cache is missing
            base_model = "yolo11n.pt"
        print(
            f"[train_yolo] Training {base_model} | imgsz={args.imgsz} epochs={args.epochs} "
            f"batch={args.batch} patience={args.patience} device={args.device} workers={args.workers}",
            flush=True,
        )
        model = YOLO(base_model)
        results = model.train(
            data=str(data_yaml),
            imgsz=args.imgsz,
            epochs=args.epochs,
            batch=args.batch,
            patience=args.patience,
            cos_lr=True,
            close_mosaic=args.close_mosaic,
            device=args.device,
            workers=args.workers,
            seed=args.seed,
            cache="ram" if args.cache else False,
            project=str(args.project.resolve()),
            name=args.name,
            exist_ok=True,
            amp=False if str(args.device).lower() == "cpu" else True,
            plots=True,
            verbose=True,
        )
        train_sec = round(time.perf_counter() - t_start, 2)
        run_dir = Path(results.save_dir)
        best_pt = run_dir / "weights" / "best.pt"
        if not best_pt.is_file():
            best_pt = run_dir / "weights" / "last.pt"
        if not best_pt.is_file():
            raise FileNotFoundError(f"Trained weights not found under {run_dir / 'weights'}")

    # Validate best.pt cleanly on val split for authoritative metrics
    print(f"[train_yolo] Validating {best_pt} ...", flush=True)
    best_model = YOLO(str(best_pt))
    val_res = best_model.val(
        data=str(data_yaml),
        imgsz=args.imgsz,
        split="val",
        device=args.device,
        workers=args.workers,
        plots=True,
        verbose=False,
    )

    # Export best.pt -> ONNX
    print(f"[train_yolo] Exporting ONNX (imgsz={args.imgsz}, opset={args.opset}, simplify=True) ...", flush=True)
    exported_path = Path(
        best_model.export(
            format="onnx",
            imgsz=args.imgsz,
            simplify=True,
            opset=args.opset,
            dynamic=False,
        )
    ).resolve()

    out_onnx = args.out_onnx.resolve()
    out_onnx.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(exported_path, out_onnx)
    onnx_size_bytes = out_onnx.stat().st_size

    # Verify ONNX compatibility with azp/detector.py
    onnx_check = verify_onnx_compatibility(out_onnx, DEFAULT_CLASSES, imgsz=args.imgsz)
    print(
        f"[train_yolo] Exported {out_onnx} ({onnx_size_bytes / (1024 * 1024):.2f} MB) | "
        f"output={onnx_check['output_shape']}",
        flush=True,
    )

    # Build per-class metrics table
    box = val_res.box
    ap_idx = [int(i) for i in getattr(box, "ap_class_index", [])]
    ap50_arr = list(getattr(box, "ap50", []))
    ap_arr = list(getattr(box, "ap", []))
    p_arr = list(getattr(box, "p", []))
    r_arr = list(getattr(box, "r", []))

    idx_pos = {cid: pos for pos, cid in enumerate(ap_idx)}
    per_class: Dict[str, Dict[str, object]] = {}
    for cid, cname in enumerate(DEFAULT_CLASSES):
        pos = idx_pos.get(cid)
        per_class[cname] = {
            "cls_id": cid,
            "train_gt_boxes": train_per_cls.get(cid, 0),
            "val_gt_boxes": val_per_cls.get(cid, 0),
            "ap50": _safe_float(ap50_arr[pos]) if pos is not None and pos < len(ap50_arr) else None,
            "ap50_95": _safe_float(ap_arr[pos]) if pos is not None and pos < len(ap_arr) else None,
            "precision": _safe_float(p_arr[pos]) if pos is not None and pos < len(p_arr) else None,
            "recall": _safe_float(r_arr[pos]) if pos is not None and pos < len(r_arr) else None,
        }

    # Count actual epochs completed from results.csv if available
    epochs_completed = args.epochs
    results_csv = run_dir / "results.csv"
    if results_csv.is_file():
        lines = [ln for ln in results_csv.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if len(lines) > 1:
            epochs_completed = len(lines) - 1

    # Render qualitative ONNX predictions on validation set
    preds_summary: Optional[Dict[str, object]] = None
    if args.render_preds is not None:
        preds_summary = render_val_predictions(
            onnx_path=out_onnx,
            dataset_root=dataset_root,
            out_dir=args.render_preds.resolve(),
            conf_thres=args.pred_conf,
        )
        print(
            f"[train_yolo] Rendered {preds_summary['val_images']} val overlays to {args.render_preds} "
            f"(neg FP: {preds_summary['negative_fp_images']}/{preds_summary['negative_val_images']} frames, "
            f"{preds_summary['negative_fp_boxes']} boxes)",
            flush=True,
        )

    # Optional main-Python `azp.py yolo-bench` verification
    azp_bench_out: Optional[Dict[str, object]] = None
    if args.verify_azp_bench:
        bench_py = args.bench_python
        if os.name == "nt" and bench_py == "python":
            # Avoid Windows CreateProcess resolving "python" to the current .venv-train interpreter
            cur_dir = Path(sys.executable).resolve().parent
            for p_dir in os.environ.get("PATH", "").split(os.pathsep):
                if not p_dir:
                    continue
                cand = Path(p_dir) / "python.exe"
                if cand.is_file() and cand.resolve().parent != cur_dir:
                    bench_py = str(cand)
                    break
        bench_frame = args.bench_frame
        if bench_frame is None:
            candidate = ROOT_DIR / "snaps" / "g3_bf4_chest3.png"
            if candidate.is_file():
                bench_frame = candidate
            else:
                bench_frame = ROOT_DIR / "snaps" / "lake_puz2.png"
        cmd = [
            bench_py,
            str(ROOT_DIR / "azp.py"),
            "yolo-bench",
            "--model",
            str(out_onnx),
            "--frame",
            str(bench_frame),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"azp.py yolo-bench failed (rc={proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
        azp_bench_out = json.loads(proc.stdout)
        print(
            f"[train_yolo] azp.py yolo-bench: avg={azp_bench_out.get('avg_ms')} ms "
            f"({azp_bench_out.get('est_fps')} FPS) providers={azp_bench_out.get('providers')}",
            flush=True,
        )

    metrics_payload: Dict[str, object] = {
        "model_base": args.model,
        "best_pt": str(best_pt),
        "onnx_path": str(out_onnx),
        "onnx_size_bytes": onnx_size_bytes,
        "onnx_size_mb": round(onnx_size_bytes / (1024.0 * 1024.0), 3),
        "opset": args.opset,
        "imgsz": args.imgsz,
        "epochs_configured": args.epochs,
        "epochs_completed": epochs_completed,
        "batch": args.batch,
        "patience": args.patience,
        "device": args.device,
        "train_time_sec": train_sec,
        "dataset": {
            "data_yaml": str(data_yaml),
            "train_images": train_cnt,
            "train_negative_images": train_neg,
            "val_images": val_cnt,
            "val_negative_images": val_neg,
            "classes": list(DEFAULT_CLASSES),
        },
        "metrics": {
            "mAP50": _safe_float(getattr(box, "map50", None)),
            "mAP50_95": _safe_float(getattr(box, "map", None)),
            "precision": _safe_float(getattr(box, "mp", None)),
            "recall": _safe_float(getattr(box, "mr", None)),
            "fitness": _safe_float(val_res.fitness),
        },
        "per_class": per_class,
        "onnx_check": onnx_check,
        "val_preds_qc": (
            {
                "dir": str(args.render_preds.resolve()),
                "conf_thres": args.pred_conf,
                "val_images": preds_summary["val_images"],
                "total_gt_boxes": preds_summary["total_gt_boxes"],
                "total_pred_boxes": preds_summary["total_pred_boxes"],
                "negative_val_images": preds_summary["negative_val_images"],
                "negative_fp_images": preds_summary["negative_fp_images"],
                "negative_fp_boxes": preds_summary["negative_fp_boxes"],
            }
            if preds_summary is not None
            else None
        ),
        "azp_bench": azp_bench_out,
    }

    out_metrics = args.out_metrics.resolve()
    out_metrics.parent.mkdir(parents=True, exist_ok=True)
    out_metrics.write_text(json.dumps(metrics_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[train_yolo] Saved metrics to {out_metrics}", flush=True)
    print(json.dumps(metrics_payload["metrics"], indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
