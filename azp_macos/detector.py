"""Optional lightweight ONNX YOLO (YOLOv8 / YOLO11) 3D object detector facade (macOS).

Re-exports the pure shared detector modules (:mod:`azp.detector_yolo`,
:mod:`azp.detector_cv`, :mod:`azp.detector_dataset`) with ZERO Win32 imports
and binds ``HybridDetector`` to :mod:`azp_macos.ocr_tpl` and dynamically
resolved ``YoloOnnxDetector``.
"""
from __future__ import annotations

from typing import Dict, Optional, Sequence

from azp.detector_cv import (
    HybridDetector as _BaseHybridDetector,
    detect_cabbage_seeds_cv,
    detect_race_rings_cv,
)
from azp.detector_dataset import (
    init_yolo_dataset,
    prelabel_yolo_dataset as _prelabel_yolo_dataset,
)
from azp.detector_yolo import (
    DEFAULT_CLASSES,
    DEFAULT_DATASET_DIR,
    DEFAULT_MODEL_PATH,
    ROOT_DIR,
    Detection,
    YoloOnnxDetector,
    _nms_numpy,
    _parse_onnx_names,
    _preferred_providers,
    _to_rgb_native,
    available_providers,
    cv2,
    decode_yolo_output,
    is_onnxruntime_available,
    letterbox_image,
    ort,
    steer_target_dx,
)

from . import ocr_tpl


class HybridDetector(_BaseHybridDetector):
    """Unified 3D detector: runs ONNX YOLO when weights exist, otherwise uses template + upgraded CV fallback."""

    def __init__(
        self,
        model_path: Optional[str] = DEFAULT_MODEL_PATH,
        conf_thres: float = 0.35,
        iou_thres: float = 0.45,
        templates_dir: str = ocr_tpl.DEFAULT_TEMPLATES_DIR,
    ) -> None:
        super().__init__(
            model_path=model_path,
            conf_thres=conf_thres,
            iou_thres=iou_thres,
            templates_dir=templates_dir,
            yolo_cls=YoloOnnxDetector,
            is_ort_available_fn=is_onnxruntime_available,
            ocr_module=ocr_tpl,
        )


def prelabel_yolo_dataset(
    dataset_dir: str = DEFAULT_DATASET_DIR,
    min_score: float = 0.76,
    classes: Sequence[str] = ("chest", "wumi", "kibo_egg", "race_ring", "cabbage_seed"),
) -> Dict[str, object]:
    """Auto-generate initial YOLO-format .txt bounding boxes across a dataset using HybridDetector."""
    return _prelabel_yolo_dataset(
        dataset_dir=dataset_dir,
        min_score=min_score,
        classes=classes,
        detector_factory=HybridDetector,
    )


__all__ = [
    "DEFAULT_CLASSES",
    "DEFAULT_DATASET_DIR",
    "DEFAULT_MODEL_PATH",
    "Detection",
    "HybridDetector",
    "ROOT_DIR",
    "YoloOnnxDetector",
    "_nms_numpy",
    "_parse_onnx_names",
    "_preferred_providers",
    "_to_rgb_native",
    "available_providers",
    "cv2",
    "decode_yolo_output",
    "detect_cabbage_seeds_cv",
    "detect_race_rings_cv",
    "init_yolo_dataset",
    "is_onnxruntime_available",
    "letterbox_image",
    "ort",
    "prelabel_yolo_dataset",
    "steer_target_dx",
]
