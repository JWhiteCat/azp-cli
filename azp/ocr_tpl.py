"""Template matching + RapidOCR (ONNX) semantic perception and anomaly recovery facade (Windows).

Re-exports the pure shared perception core from :mod:`azp.ocr_engine` and
:mod:`azp.screen_semantics` alongside the Windows live :func:`recover_anomaly`
executor from :mod:`azp.recovery`.
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
from PIL import Image

from . import input_ctl as ctl
from . import ocr_engine as _engine
from . import recovery as _recovery
from . import screen_semantics as _semantics
from . import vision
from .ocr_engine import (
    DEFAULT_TEMPLATES_DIR,
    ROOT_DIR,
    RapidOCR,
    _to_rgb_1080,
    _to_rgb_native,
    cv2,
    get_ocr,
    is_cv2_available,
    is_ocr_available,
    list_templates,
    load_template,
    match_template,
    reset_caches,
)
from .screen_semantics import (
    MAP_UI_EXCLUSION_BOXES,
    _classify_interact_text,
    _detect_map_red_bosses,
    _in_ui_exclusion,
    _interact_labels,
    _parse_material_ratio,
    _parse_meters,
)
from .win import capture_client, focus_game

ImageInput = Union[str, Image.Image, np.ndarray]


def ocr_roi(
    img: ImageInput,
    roi: Optional[Tuple[int, int, int, int]] = None,
    min_score: float = 0.48,
    anchor: str = "stretch",
) -> Dict[str, object]:
    """Run RapidOCR on a 1920x1080 frame (or crop ROI) and return boxes in 1920x1080 coords."""
    return _engine.ocr_roi(img, roi=roi, min_score=min_score, anchor=anchor, ocr_fn=get_ocr)


def read_interact_prompt(img: ImageInput) -> Dict[str, object]:
    """Check if the [F] interact pill is visible and OCR its Chinese prompt label(s)."""
    return _semantics.read_interact_prompt(
        img,
        ocr_roi_fn=ocr_roi,
        detect_interact_fn=vision.detect_interact_prompt,
    )


def detect_floating_markers(
    img: ImageInput,
    kinds: Sequence[str] = ("chest", "challenge", "wumi", "egg"),
    use_ocr: bool = True,
    threshold: float = 0.74,
    templates_dir: str = DEFAULT_TEMPLATES_DIR,
) -> List[Dict[str, object]]:
    """Detect 3D floating HUD markers (chest/challenge/wumi/egg) and optionally OCR their distance (m)."""
    return _semantics.detect_floating_markers(
        img,
        kinds=kinds,
        use_ocr=use_ocr,
        threshold=threshold,
        templates_dir=templates_dir,
        match_template_fn=match_template,
        ocr_roi_fn=ocr_roi,
        is_ocr_available_fn=is_ocr_available,
    )


def detect_world_map_pois(
    img: ImageInput,
    use_ocr: bool = False,
    templates_dir: str = DEFAULT_TEMPLATES_DIR,
) -> Dict[str, object]:
    """Extract world-map POIs (Star Veins, locked Booster Facilities, shops, World Bosses)."""
    return _semantics.detect_world_map_pois(
        img,
        use_ocr=use_ocr,
        templates_dir=templates_dir,
        match_template_fn=match_template,
        ocr_roi_fn=ocr_roi,
        is_ocr_available_fn=is_ocr_available,
    )


def detect_screen_anomaly(
    img: ImageInput,
    use_ocr: bool = True,
) -> Dict[str, object]:
    """Classify non-HUD / anomalous screens (revive, tutorial, confirm modal, build panel, floating tip)."""
    return _semantics.detect_screen_anomaly(
        img,
        use_ocr=use_ocr,
        hud_state_fn=vision.check_hud_state,
        ocr_roi_fn=ocr_roi,
        is_ocr_available_fn=is_ocr_available,
    )


def recover_anomaly(
    auto_confirm_repair: bool = False,
    dry_run: bool = False,
    frame_path: Optional[str] = None,
) -> Dict[str, object]:
    """Detect anomalous screens and optionally execute the safe recovery action live."""
    return _recovery.recover_anomaly(
        auto_confirm_repair=auto_confirm_repair,
        dry_run=dry_run,
        frame_path=frame_path,
        detect_anomaly_fn=detect_screen_anomaly,
    )


__all__ = [
    "DEFAULT_TEMPLATES_DIR",
    "MAP_UI_EXCLUSION_BOXES",
    "ROOT_DIR",
    "RapidOCR",
    "_classify_interact_text",
    "_detect_map_red_bosses",
    "_in_ui_exclusion",
    "_interact_labels",
    "_parse_material_ratio",
    "_parse_meters",
    "_to_rgb_1080",
    "_to_rgb_native",
    "capture_client",
    "ctl",
    "cv2",
    "detect_floating_markers",
    "detect_screen_anomaly",
    "detect_world_map_pois",
    "focus_game",
    "get_ocr",
    "is_cv2_available",
    "is_ocr_available",
    "list_templates",
    "load_template",
    "match_template",
    "ocr_roi",
    "read_interact_prompt",
    "recover_anomaly",
    "reset_caches",
    "time",
]
