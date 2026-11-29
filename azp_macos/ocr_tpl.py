"""Template matching + RapidOCR (ONNX) semantic perception and Web CDP anomaly recovery (macOS).

Re-exports the pure shared perception core from :mod:`azp.ocr_engine` and
:mod:`azp.screen_semantics` (with ZERO Win32 imports), binds responsive
:mod:`azp_macos.vision` geometry, and implements macOS Web CDP :func:`recover_anomaly`.
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
from PIL import Image

from azp import ocr_engine as _engine
from azp import screen_semantics as _semantics
from azp.ocr_engine import (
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
from azp.screen_semantics import (
    MAP_UI_EXCLUSION_BOXES,
    _classify_interact_text,
    _detect_map_red_bosses,
    _in_ui_exclusion,
    _interact_labels,
    _parse_material_ratio,
    _parse_meters,
)

from . import input_ctl as ctl
from . import vision
from .bridge import BridgeClient
from .web_win import capture_canvas_pil

ImageInput = Union[str, Image.Image, np.ndarray]


def ocr_roi(
    img: ImageInput,
    roi: Optional[Tuple[int, int, int, int]] = None,
    min_score: float = 0.48,
    anchor: str = "stretch",
) -> Dict[str, object]:
    """OCR a canonical ROI, optionally mapping a Unity HUD anchor, with canonical output boxes."""
    return _engine.ocr_roi(img, roi=roi, min_score=min_score, anchor=anchor, ocr_fn=get_ocr)


def read_interact_prompt(img: ImageInput) -> Dict[str, object]:
    """Check if the [F] interact pill is visible and OCR its Chinese prompt label(s)."""
    return _semantics.read_interact_prompt(
        img,
        ocr_roi_fn=ocr_roi,
        detect_interact_fn=vision.detect_interact_prompt,
        anchor="center",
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
    client: Optional[BridgeClient] = None,
    auto_confirm_repair: bool = False,
    dry_run: bool = False,
    frame_path: Optional[str] = None,
    abort_fn=None,
) -> Dict[str, object]:
    """Detect anomalous screens and optionally execute the safe recovery action live via Web CDP."""
    if frame_path is not None:
        det = detect_screen_anomaly(frame_path, use_ocr=is_ocr_available())
        return {"ok": True, "dry_run": True, "detected": det, "executed": None}

    c = client or BridgeClient()
    img, _ = capture_canvas_pil(c)
    det = detect_screen_anomaly(img, use_ocr=is_ocr_available())
    kind = str(det["anomaly"])
    action = str(det["action"])
    if dry_run or kind in ("normal", "loading"):
        return {"ok": True, "dry_run": dry_run, "detected": det, "executed": None}

    executed = None

    def takeover_result() -> Dict[str, object]:
        return {
            "ok": False,
            "aborted": True,
            "stop_reason": "user_takeover",
            "dry_run": False,
            "detected": det,
            "executed": executed,
        }

    if abort_fn is not None and abort_fn():
        return takeover_result()
    if kind == "revive":
        ctl.click(c, 945, 795, anchor="center")
        time.sleep(6.0)
        executed = "clicked_revive"
    elif kind == "tutorial_modal":
        if action == "page_and_close_tutorial":
            for _ in range(3):
                if abort_fn is not None and abort_fn():
                    return takeover_result()
                ctl.press_key(c, "d", hold=0.06)
                executed = "paged_tutorial"
                time.sleep(0.45)
        if abort_fn is not None and abort_fn():
            return takeover_result()
        ctl.click(c, 960, 865, anchor="bc")
        time.sleep(0.7)
        executed = "closed_tutorial"
    elif kind == "confirm_dialog":
        mat = det.get("materials")
        if action == "confirm" and (auto_confirm_repair or mat is None):
            ctl.click(c, 1245, 660, anchor="center")
            time.sleep(2.5)
            executed = "confirmed_dialog"
        else:
            ctl.click(c, 950, 660, anchor="center")
            time.sleep(0.5)
            executed = "cancelled_dialog"
    elif kind == "build_panel":
        if action == "build" and auto_confirm_repair:
            ctl.click(c, 1570, 885, anchor="br")
            executed = "clicked_build"
            time.sleep(3.0)
            if abort_fn is not None and abort_fn():
                return takeover_result()
            ctl.click(c, 1865, 50, anchor="tr")
            executed = "built_and_closed"
        else:
            ctl.click(c, 1865, 50, anchor="tr")
            executed = "closed_build_panel"
        time.sleep(0.5)
    elif kind == "floating_tip":
        ctl.click(c, 840, 210, anchor="tc")
        executed = "clicked_tip"
        time.sleep(0.35)
        if abort_fn is not None and abort_fn():
            return takeover_result()
        ctl.click(c, 960, 920, anchor="bc")
        executed = "dismissed_tip"

    return {"ok": True, "dry_run": False, "detected": det, "executed": executed}


__all__ = [
    "BridgeClient",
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
    "capture_canvas_pil",
    "ctl",
    "cv2",
    "detect_floating_markers",
    "detect_screen_anomaly",
    "detect_world_map_pois",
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
