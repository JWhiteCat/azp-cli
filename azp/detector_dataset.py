"""Pure YOLO dataset scaffolding & auto-prelabeling pipeline (zero Win32 / macOS I/O imports)."""
from __future__ import annotations

import json
import os
import random
import shlex
from typing import Callable, Dict, List, Optional, Sequence

from PIL import Image

from . import vision
from .detector_cv import HybridDetector
from .detector_yolo import DEFAULT_CLASSES, DEFAULT_DATASET_DIR, ROOT_DIR, _to_rgb_native


def init_yolo_dataset(
    out_dir: str = DEFAULT_DATASET_DIR,
    snaps_dir: str = os.path.join(ROOT_DIR, "snaps"),
    val_ratio: float = 0.15,
    max_images: int = 120,
    mask_uid: bool = True,
    seed: int = 42,
) -> Dict[str, object]:
    """Bootstrap an Ultralytics YOLOv8/YOLO11 training dataset from existing UID-masked snaps/."""
    for sub in ("images/train", "images/val", "labels/train", "labels/val"):
        os.makedirs(os.path.join(out_dir, sub), exist_ok=True)

    # Include compressed browser captures (.jpg/.jpeg) as well as native PC PNGs.
    image_paths: List[str] = []
    if os.path.isdir(snaps_dir):
        for name in sorted(os.listdir(snaps_dir)):
            if not name.lower().endswith((".png", ".jpg", ".jpeg")):
                continue
            low = name.lower()
            if any(skip in low for skip in ("map", "menu", "f1", "f2", "f5", "valley", "codex", "ach", "panel", "idle_chk")):
                continue
            image_paths.append(os.path.join(snaps_dir, name))

    rng = random.Random(seed)
    if len(image_paths) > max_images:
        picked = sorted(rng.sample(image_paths, max_images))
    else:
        picked = image_paths

    rng.shuffle(picked)
    n_val = max(1, int(round(len(picked) * val_ratio))) if len(picked) >= 4 else 0
    val_set = set(picked[:n_val])

    copied_train = 0
    copied_val = 0
    for src in picked:
        split = "val" if src in val_set else "train"
        dst_img = os.path.join(out_dir, "images", split, os.path.basename(src))
        dst_lbl = os.path.join(out_dir, "labels", split, os.path.splitext(os.path.basename(src))[0] + ".txt")
        if mask_uid:
            vision.mask_uid_image(src, out_path=dst_img)
        else:
            with Image.open(src) as opened:
                opened.convert("RGB").save(dst_img)
        if not os.path.exists(dst_lbl):
            with open(dst_lbl, "w", encoding="utf-8") as f:
                f.write("")
        if split == "val":
            copied_val += 1
        else:
            copied_train += 1

    # Write Ultralytics data.yaml & classes.txt
    yaml_lines = [
        f"path: {json.dumps(os.path.abspath(out_dir).replace(os.sep, '/'))}",
        "train: images/train",
        "val: images/val",
        "",
        "names:",
    ]
    for i, cname in enumerate(DEFAULT_CLASSES):
        yaml_lines.append(f"  {i}: {cname}")
    data_yaml = os.path.join(out_dir, "data.yaml")
    with open(data_yaml, "w", encoding="utf-8") as f:
        f.write("\n".join(yaml_lines) + "\n")

    classes_txt = os.path.join(out_dir, "classes.txt")
    with open(classes_txt, "w", encoding="utf-8") as f:
        f.write("\n".join(DEFAULT_CLASSES) + "\n")

    readme = os.path.join(out_dir, "README_TRAIN.md")
    with open(readme, "w", encoding="utf-8") as f:
        f.write(
            "# AZP YOLO11n / YOLOv8n Training & ONNX Export Guide\n\n"
            "1. Pre-label images automatically using AZP templates + CV:\n"
            "   ```bash\n"
            f"   python3 azp.py yolo-prelabel --dataset {shlex.quote(os.path.abspath(out_dir))}\n"
            "   ```\n"
            "2. Review/refine labels in LabelImg / X-AnyLabeling / Roboflow.\n"
            "3. Train a lightweight nano model and export to ONNX (in an environment with `ultralytics`):\n"
            "   ```bash\n"
            f"   yolo detect train model=yolo11n.pt data={shlex.quote(os.path.abspath(data_yaml))} imgsz=640 epochs=80 batch=16\n"
            "   yolo export model=runs/detect/train/weights/best.pt format=onnx imgsz=640 simplify=True\n"
            "   ```\n"
            "4. Copy the exported `best.onnx` to `models/azp_yolo.onnx`.\n"
            "5. Verify zero-PyTorch ONNXRuntime speed:\n"
            "   ```bash\n"
            "   python3 azp.py yolo-bench --model models/azp_yolo.onnx --frame snaps/lake_puz2.png\n"
            "   ```\n"
        )

    return {
        "ok": True,
        "out_dir": os.path.abspath(out_dir),
        "train_images": copied_train,
        "val_images": copied_val,
        "classes": list(DEFAULT_CLASSES),
        "data_yaml": data_yaml,
        "uid_masked": mask_uid,
    }


def prelabel_yolo_dataset(
    dataset_dir: str = DEFAULT_DATASET_DIR,
    min_score: float = 0.76,
    classes: Sequence[str] = ("chest", "wumi", "kibo_egg", "race_ring", "cabbage_seed"),
    *,
    detector_factory: Optional[Callable[..., HybridDetector]] = None,
) -> Dict[str, object]:
    """Auto-generate initial YOLO-format .txt bounding boxes across a dataset using HybridDetector."""
    factory = detector_factory if detector_factory is not None else HybridDetector
    det = factory(model_path=None, conf_thres=min_score)
    labeled_files = 0
    total_boxes = 0
    per_class: Dict[str, int] = {}

    for split in ("train", "val"):
        img_dir = os.path.join(dataset_dir, "images", split)
        lbl_dir = os.path.join(dataset_dir, "labels", split)
        if not os.path.isdir(img_dir):
            continue
        os.makedirs(lbl_dir, exist_ok=True)
        for fname in sorted(os.listdir(img_dir)):
            if not fname.lower().endswith((".png", ".jpg", ".jpeg")):
                continue
            fpath = os.path.join(img_dir, fname)
            rgb = _to_rgb_native(fpath)
            dets, _ = det.detect_rgb(rgb, classes=classes, use_ocr=False)
            dets = [d for d in dets if d.score >= min_score]
            lines: List[str] = []
            for d in dets:
                cx_n = max(0.0, min(1.0, d.cx / 1920.0))
                cy_n = max(0.0, min(1.0, d.cy / 1080.0))
                w_n = max(0.001, min(1.0, d.w / 1920.0))
                h_n = max(0.001, min(1.0, d.h / 1080.0))
                lines.append(f"{d.cls_id} {cx_n:.6f} {cy_n:.6f} {w_n:.6f} {h_n:.6f}")
                per_class[d.label] = per_class.get(d.label, 0) + 1
            lbl_path = os.path.join(lbl_dir, os.path.splitext(fname)[0] + ".txt")
            with open(lbl_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + ("\n" if lines else ""))
            if lines:
                labeled_files += 1
                total_boxes += len(lines)

    return {
        "ok": True,
        "dataset_dir": os.path.abspath(dataset_dir),
        "labeled_files": labeled_files,
        "total_boxes": total_boxes,
        "per_class": per_class,
    }


__all__ = [
    "init_yolo_dataset",
    "prelabel_yolo_dataset",
]
