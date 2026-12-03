"""Pure semantic screen perception for AzurPromilia (zero Win32 / macOS I/O imports).

Includes:
- ``read_interact_prompt`` & ``_classify_interact_text`` & ``_interact_labels``
- ``detect_floating_markers`` (3D floating HUD icons + OCR meter distance parsing)
- ``detect_world_map_pois`` (world-map Star Veins, locked facilities, shops, red World Bosses)
- ``detect_screen_anomaly`` (decomposed per-anomaly classifiers for confirm dialogs, revive
  screens, tutorial modals, Booster Facility build panels, and floating tips)
"""
from __future__ import annotations

import os
import re
from typing import Callable, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
from PIL import Image

from . import vision
from ._compat import ndimage
from .coords import CanvasGeometry
from .ocr_engine import (
    DEFAULT_TEMPLATES_DIR,
    _geom_from_array,
    _to_rgb_1080,
    _to_rgb_native,
    is_ocr_available,
    match_template,
    ocr_roi,
)
from .vision import MAP_UI_EXCLUSION_BOXES

ImageInput = Union[str, os.PathLike[str], Image.Image, np.ndarray]


def _classify_interact_text(text: str) -> str:
    t = text.strip()
    if any(k in t for k in ("宝箱", "秘藏", "箱")):
        return "chest"
    if any(k in t for k in ("修复", "建造", "增效")):
        return "facility"
    if any(k in t for k in ("星脉", "节点", "激活", "锚点")):
        return "star_vein"
    if any(k in t for k in ("拍照", "寻觅潜影", "潜影", "留影")):
        return "photo_spot"
    if any(k in t for k in ("挑战", "开启", "试炼", "祖赞卡", "菜鸡", "竞赛", "变身")):
        return "challenge"
    if any(k in t for k in ("乌咪", "星律", "调查", "奇波蛋")):
        return "collectible"
    if any(k in t for k in ("帮助", "交给", "提交", "交付", "汇报", "倾听", "询问", "告诉", "寻找", "查看")):
        return "quest"
    if any(k in t for k in ("交谈", "对话", "商店", "购买")):
        return "npc"
    if any(
        k in t
        for k in (
            "元素祭坛",
            "祭坛",
            "坛",
            "采集小屋",
            "星辉矿场",
            "采矿场",
            "伐木场",
            "采石场",
            "林果园",
            "投食点",
            "矿场",
            "仓库",
            "拆除",
            "牧场",
        )
    ):
        return "built_facility"
    if t:
        return "gather"
    return "unknown"


def _interact_labels(items: List[Dict[str, object]]) -> List[str]:
    """Filter out left-hand [F] keycap OCR artifacts (e.g. 'F'/'K') from interact labels."""
    labels: List[str] = []
    for item in items:
        text = str(item["text"])
        center = item["center"]  # type: ignore[index]
        keycap = float(center[0]) < 1200 and re.fullmatch(r"[\[\]A-Za-z]{1,3}", text)
        if not keycap:
            labels.append(text)
    return labels


def read_interact_prompt(
    img: ImageInput,
    *,
    ocr_roi_fn: Callable[..., Dict[str, object]] = ocr_roi,
    detect_interact_fn: Callable[[np.ndarray], Tuple[bool, float]] = vision.detect_interact_prompt,
    anchor: str = "center",
) -> Dict[str, object]:
    """Check if the [F] interact pill is visible and OCR its Chinese prompt label(s)."""
    arr = _to_rgb_native(img)
    has_f, ratio = detect_interact_fn(arr)
    if not has_f and ratio < 0.25:
        return {"has_interact_f": False, "ratio": ratio, "options": [], "primary": "", "category": "none"}

    # [F] prompt list sits at x=1140..1540, y=515..695
    ocr_res = ocr_roi_fn(arr, roi=(1140, 515, 1540, 695), min_score=0.45, anchor=anchor)
    items = ocr_res["items"]  # type: ignore[assignment]
    options = _interact_labels(items)
    if not options and (has_f or ratio >= 0.35):
        # Tight crop recovers short 2-4 char Chinese labels softened by 720p H.264 streams.
        ocr_res = ocr_roi_fn(arr, roi=(1175, 540, 1460, 594), min_score=0.40, anchor=anchor)
        items = ocr_res["items"]  # type: ignore[assignment]
        options = _interact_labels(items)
    primary = options[0] if options else ""
    # Check if the left icon inside the primary [F] pill has the sky-blue quest lotus badge
    arr1080 = _to_rgb_1080(arr)
    icon_roi = arr1080[548:590, 1148:1196].astype(np.int16)
    blue_px = int(
        (
            (icon_roi[:, :, 2] > 185)
            & (icon_roi[:, :, 1] > 145)
            & (icon_roi[:, :, 0] < 145)
            & ((icon_roi[:, :, 2] - icon_roi[:, :, 0]) > 65)
        ).sum()
    )
    is_quest_icon = blue_px >= 55
    cat = _classify_interact_text(primary)
    if is_quest_icon and cat in ("gather", "unknown") and not any(k in primary for k in ("商店", "购买", "灌木", "红茄", "树", "草", "花", "果", "矿")):
        cat = "quest"
    return {
        "has_interact_f": has_f,
        "ratio": ratio,
        "options": options,
        "primary": primary,
        "category": cat,
        "is_quest_icon": is_quest_icon,
        "ocr_ms": ocr_res["elapsed_ms"],
        "raw": items,
    }


def _parse_meters(text: str) -> Optional[int]:
    m = re.search(r"(\d{1,4})\s*[mM米]", text)
    if m:
        return int(m.group(1))
    # Sometimes OCR drops 'm' on small distance pills: accept 1..999 pure digits
    m2 = re.fullmatch(r"\d{1,3}", text.strip())
    if m2:
        return int(m2.group(0))
    return None


def detect_floating_markers(
    img: ImageInput,
    kinds: Sequence[str] = ("chest", "challenge", "wumi", "egg"),
    use_ocr: bool = True,
    threshold: float = 0.74,
    templates_dir: str = DEFAULT_TEMPLATES_DIR,
    *,
    match_template_fn: Callable[..., List[Dict[str, object]]] = match_template,
    ocr_roi_fn: Callable[..., Dict[str, object]] = ocr_roi,
    is_ocr_available_fn: Callable[[], bool] = is_ocr_available,
) -> List[Dict[str, object]]:
    """Detect 3D floating HUD markers (chest/challenge/wumi/egg) and optionally OCR their distance (m)."""
    native = _to_rgb_native(img)
    arr = _to_rgb_1080(native)
    th_base = float(threshold)
    tpl_map = {
        "chest": ("hud_chest", max(0.76, th_base)),
        "challenge": ("hud_challenge", th_base),
        "wumi": ("hud_wumi", th_base),
        "egg": ("hud_egg", min(0.82, th_base + 0.03)),
        "quest": ("hud_quest", max(0.76, th_base)),
    }
    # Exclude minimap (top-left), top HUD bar, right party list, bottom skill bar
    vp_roi = (120, 120, 1740, 910)
    found: List[Dict[str, object]] = []
    for kind in kinds:
        if kind not in tpl_map:
            continue
        tpl_name, th = tpl_map[kind]
        try:
            hits = match_template_fn(
                native,
                tpl_name,
                roi=vp_roi,
                threshold=th,
                scales=(0.90, 0.96, 1.0, 1.05),
                nms_dist=36.0,
                max_results=8,
                templates_dir=templates_dir,
            )
        except FileNotFoundError:
            continue
        for h in hits:
            cx, cy = float(h["x"]), float(h["y"])
            # Skip minimap circle area even inside vp_roi
            if cx < 260 and cy < 235:
                continue
            dist_m: Optional[int] = None
            dist_text = ""
            if use_ocr and is_ocr_available_fn():
                sub_roi = (int(cx - 46), int(cy + 12), int(cx + 46), int(cy + 56))
                ores = ocr_roi_fn(arr, roi=sub_roi, min_score=0.40)
                dist_text = str(ores["joined"])
                for it in ores["items"]:  # type: ignore[attr-defined]
                    val = _parse_meters(str(it["text"]))
                    if val is not None:
                        dist_m = val
                        break
            err_x = round(cx - 960.0, 1)
            found.append(
                {
                    "kind": kind,
                    "x": round(cx, 1),
                    "y": round(cy, 1),
                    "box": h["box"],
                    "score": h["score"],
                    "distance_m": dist_m,
                    "distance_text": dist_text,
                    "err_x": err_x,
                    "steer_dx": int(round(err_x * 0.55)),
                }
            )
    found.sort(key=lambda m: (m["distance_m"] if m["distance_m"] is not None else 9999, -float(m["score"])))
    return found


def _in_ui_exclusion(x: float, y: float) -> bool:
    for x1, y1, x2, y2 in MAP_UI_EXCLUSION_BOXES:
        if x1 <= x <= x2 and y1 <= y <= y2:
            return True
    return False


def _detect_map_red_bosses(arr: np.ndarray) -> List[Dict[str, object]]:
    """Detect red World Boss danger circles on a 1920x1080 world-map screenshot."""
    a = arr.astype(np.int16)
    red = (a[:, :, 0] > 175) & (a[:, :, 1] < 85) & (a[:, :, 2] < 85) & ((a[:, :, 0] - a[:, :, 1]) > 95)
    for x1, y1, x2, y2 in MAP_UI_EXCLUSION_BOXES:
        red[y1:y2, x1:x2] = False
    merged = ndimage.binary_dilation(red, iterations=3)
    labeled, n = ndimage.label(merged)
    bosses: List[Dict[str, object]] = []
    for idx in range(1, n + 1):
        comp = (labeled == idx) & red
        cnt = int(comp.sum())
        if cnt < 180 or cnt > 9000:
            continue
        ys, xs = np.where(comp)
        cx, cy = float(xs.mean()), float(ys.mean())
        w, h = float(xs.max() - xs.min()), float(ys.max() - ys.min())
        if w < 18 or h < 18 or w > 140 or h > 140:
            continue
        bosses.append(
            {
                "kind": "boss",
                "x": round(cx, 1),
                "y": round(cy, 1),
                "box": [round(float(xs.min()), 1), round(float(ys.min()), 1), round(float(xs.max()), 1), round(float(ys.max()), 1)],
                "score": round(min(0.99, 0.70 + cnt / 4000.0), 3),
                "safe_click": cy < 885.0,
                "needs_drag_dy": round(600.0 - cy, 1) if cy >= 885.0 else 0.0,
            }
        )
    return bosses


def detect_world_map_pois(
    img: ImageInput,
    use_ocr: bool = False,
    templates_dir: str = DEFAULT_TEMPLATES_DIR,
    *,
    match_template_fn: Callable[..., List[Dict[str, object]]] = match_template,
    ocr_roi_fn: Callable[..., Dict[str, object]] = ocr_roi,
    is_ocr_available_fn: Callable[[], bool] = is_ocr_available,
) -> Dict[str, object]:
    """Extract world-map POIs (Star Veins, locked Booster Facilities, shops, World Bosses).

    Output ``(x, y)`` coordinates align directly with ``navmesh`` (1920x1080 map space)
    and include ``safe_click`` / ``needs_drag_dy`` guards for bottom zoom-bar protection.
    """
    native = _to_rgb_native(img)
    arr = _to_rgb_1080(native)
    spec = [
        ("star_vein_active", "map_star_vein_active", 0.72),
        ("star_vein_locked", "map_star_vein_locked", 0.72),
        ("facility_locked", "map_padlock", 0.74),
        ("shop_bag", "map_bag_shop", 0.74),
    ]
    pois: List[Dict[str, object]] = []
    for kind, tpl_name, th in spec:
        try:
            hits = match_template_fn(
                native,
                tpl_name,
                threshold=th,
                scales=(0.95, 1.0, 1.05),
                nms_dist=34.0,
                max_results=16,
                templates_dir=templates_dir,
            )
        except FileNotFoundError:
            continue
        for h in hits:
            cx, cy = float(h["x"]), float(h["y"])
            if _in_ui_exclusion(cx, cy):
                continue
            pois.append(
                {
                    "kind": kind,
                    "x": round(cx, 1),
                    "y": round(cy, 1),
                    "box": h["box"],
                    "score": h["score"],
                    "safe_click": cy < 885.0,
                    "needs_drag_dy": round(600.0 - cy, 1) if cy >= 885.0 else 0.0,
                }
            )

    bosses = _detect_map_red_bosses(arr)
    if use_ocr and is_ocr_available_fn():
        for b in bosses:
            cx, cy = float(b["x"]), float(b["y"])
            ores = ocr_roi_fn(arr, roi=(int(cx - 90), int(cy + 15), int(cx + 90), int(cy + 65)), min_score=0.45)
            b["label"] = str(ores["joined"])
    pois.extend(bosses)

    # Deduplicate overlapping detections of the same kind (prefer higher score)
    pois.sort(key=lambda p: float(p["score"]), reverse=True)
    deduped: List[Dict[str, object]] = []
    for p in pois:
        if any(
            p["kind"] == q["kind"] and (float(p["x"]) - float(q["x"])) ** 2 + (float(p["y"]) - float(q["y"])) ** 2 < 32.0 ** 2
            for q in deduped
        ):
            continue
        deduped.append(p)

    counts: Dict[str, int] = {}
    for p in deduped:
        k = str(p["kind"])
        counts[k] = counts.get(k, 0) + 1
    return {"ok": True, "count": len(deduped), "counts": counts, "pois": deduped}


def _parse_material_ratio(text: str) -> Optional[Dict[str, object]]:
    m = re.search(r"(\d+)\s*/\s*(\d+)", text)
    if not m:
        return None
    have, need = int(m.group(1)), int(m.group(2))
    return {"have": have, "need": need, "enough": have >= need}


def _crop_anchored(
    arr: np.ndarray,
    geom: CanvasGeometry,
    box: Tuple[int, int, int, int],
    anchor: str,
) -> np.ndarray:
    x1, y1, x2, y2 = geom.map_box(*box, anchor=anchor)
    return arr[y1:y2, x1:x2]


def _classify_confirm_dialog(
    arr: np.ndarray,
    hud: Dict[str, object],
    use_ocr: bool,
    ocr_roi_fn: Callable[..., Dict[str, object]],
    is_ocr_available_fn: Callable[[], bool],
) -> Dict[str, object]:
    """Classify a centered white confirm modal (修复建筑 / 离开家园 / 提示)."""
    info: Dict[str, object] = {
        "anomaly": "confirm_dialog",
        "confirm_xy": [1258, 676],
        "cancel_xy": [950, 676],
        "hud": hud,
    }
    if use_ocr and is_ocr_available_fn():
        ores = ocr_roi_fn(arr, roi=(640, 380, 1410, 720), min_score=0.45, anchor="center")
        joined = str(ores["joined"])
        info["text"] = joined
        mat = _parse_material_ratio(joined)
        if mat is not None:
            info["materials"] = mat
            info["action"] = "confirm" if mat["enough"] else "cancel"
        elif "离开家园" in joined:
            info["action"] = "confirm"
        else:
            info["action"] = "inspect"
    else:
        info["action"] = "confirm"
    return info


def _detect_revive_screen(
    arr: np.ndarray,
    geom: CanvasGeometry,
    hud: Dict[str, object],
    use_ocr: bool,
    ocr_roi_fn: Callable[..., Dict[str, object]],
    is_ocr_available_fn: Callable[[], bool],
) -> Optional[Dict[str, object]]:
    """Detect death / CHALLENGE FAILED revive screen with centered white revive button."""
    btn_revive = _crop_anchored(arr, geom, (820, 770, 1070, 820), "center")
    top_area = _crop_anchored(arr, geom, (400, 40, 1520, 180), "tc")
    if btn_revive.size == 0 or top_area.size == 0:
        return None
    btn_bright = float(((btn_revive[:, :, 0] > 215) & (btn_revive[:, :, 1] > 215) & (btn_revive[:, :, 2] > 215)).mean())
    top_dark = float(top_area.mean())
    if not (btn_bright > 0.72 and top_dark < 75.0):
        return None

    ocr_text = ""
    confirmed = False
    if use_ocr and is_ocr_available_fn():
        ores = ocr_roi_fn(arr, roi=(600, 230, 1320, 845), min_score=0.45, anchor="center")
        ocr_text = str(ores["joined"])
        if any(k in ocr_text.upper() for k in ("CHALLENGE", "FAILE", "HALLENGE")) or any(
            k in ocr_text for k in ("复苏", "提升队伍实力")
        ):
            confirmed = True
    else:
        confirmed = True
    if not confirmed:
        return None
    return {
        "anomaly": "revive",
        "action": "click",
        "click_xy": [945, 795],
        "text": ocr_text,
        "hud": hud,
    }


def _detect_tutorial_modal(
    arr: np.ndarray,
    geom: CanvasGeometry,
    hud: Dict[str, object],
    use_ocr: bool,
    ocr_roi_fn: Callable[..., Dict[str, object]],
    is_ocr_available_fn: Callable[[], bool],
) -> Optional[Dict[str, object]]:
    """Detect full-screen tutorial modal (dark top/bottom bands with centered media frame)."""
    mid_frame = _crop_anchored(arr, geom, (450, 255, 1470, 725), "center")
    top_band = _crop_anchored(arr, geom, (200, 20, 1720, 150), "tc")
    bot_band = _crop_anchored(arr, geom, (200, 920, 1720, 1050), "bc")
    if mid_frame.size == 0 or top_band.size == 0 or bot_band.size == 0:
        return None
    if not (float(top_band.mean()) < 90.0 and float(bot_band.mean()) < 90.0 and float(mid_frame.std()) > 32.0):
        return None

    ocr_text = ""
    has_close = False
    has_next = False
    if use_ocr and is_ocr_available_fn():
        ores_top = ocr_roi_fn(arr, roi=(720, 170, 1200, 255), min_score=0.45, anchor="center")
        ores_bot = ocr_roi_fn(arr, roi=(640, 725, 1280, 945), min_score=0.45, anchor="center")
        ocr_text = " | ".join(x for x in (str(ores_top["joined"]), str(ores_bot["joined"])) if x)
        has_close = "关闭" in ocr_text
        has_next = ("翻页" in ocr_text) or ("左右箭头" in ocr_text)
    if not (has_close or has_next):
        return None
    return {
        "anomaly": "tutorial_modal",
        "action": "close_tutorial" if has_close else "page_and_close_tutorial",
        "close_xy": [960, 865],
        "text": ocr_text,
        "hud": hud,
    }


def _detect_build_panel(
    arr: np.ndarray,
    geom: CanvasGeometry,
    hud: Dict[str, object],
    use_ocr: bool,
    ocr_roi_fn: Callable[..., Dict[str, object]],
    is_ocr_available_fn: Callable[[], bool],
) -> Optional[Dict[str, object]]:
    """Detect right-hand Booster Facility build parchment card (建造增效设施 / 已建造)."""
    card = _crop_anchored(arr, geom, (1345, 165, 1795, 930), "mr")
    if card.size == 0:
        return None
    card_cream = float(((card[:, :, 0] > 215) & (card[:, :, 1] > 210) & (card[:, :, 2] > 195)).mean())
    if card_cream <= 0.45:
        return None

    ocr_text = ""
    action = "close_panel"
    if use_ocr and is_ocr_available_fn():
        ores = ocr_roi_fn(arr, roi=(1350, 150, 1790, 940), min_score=0.45, anchor="mr")
        ocr_text = str(ores["joined"])
        if "已建造" in ocr_text:
            action = "close_panel"
        elif "建造" in ocr_text:
            action = "build"
    return {
        "anomaly": "build_panel",
        "action": action,
        "build_xy": [1570, 888],
        "close_xy": [1865, 50],
        "text": ocr_text,
        "hud": hud,
    }


def _detect_floating_tip(
    arr: np.ndarray,
    geom: CanvasGeometry,
    hud: Dict[str, object],
    use_ocr: bool,
    ocr_roi_fn: Callable[..., Dict[str, object]],
    is_ocr_available_fn: Callable[[], bool],
) -> Optional[Dict[str, object]]:
    """Detect in-world frozen floating tip bubble (e.g. 头目、特异体、幻域兽警惕性较高)."""
    tip_box = _crop_anchored(arr, geom, (665, 165, 1005, 260), "tc")
    if tip_box.size == 0:
        return None
    tip_white = float(((tip_box[:, :, 0] > 205) & (tip_box[:, :, 1] > 210) & (tip_box[:, :, 2] > 215)).mean())
    if tip_white <= 0.58:
        return None

    ocr_text = ""
    if use_ocr and is_ocr_available_fn():
        ores = ocr_roi_fn(arr, roi=(655, 160, 1020, 275), min_score=0.45, anchor="tc")
        ocr_text = str(ores["joined"])
    if not (ocr_text or tip_white > 0.68):
        return None
    return {
        "anomaly": "floating_tip",
        "action": "dismiss",
        "click_xy": [840, 210],
        "text": ocr_text,
        "hud": hud,
    }


def detect_screen_anomaly(
    img: ImageInput,
    use_ocr: bool = True,
    *,
    hud_state_fn: Callable[[np.ndarray], Dict[str, object]] = vision.check_hud_state,
    ocr_roi_fn: Callable[..., Dict[str, object]] = ocr_roi,
    is_ocr_available_fn: Callable[[], bool] = is_ocr_available,
) -> Dict[str, object]:
    """Classify non-HUD / anomalous screens (revive, tutorial, confirm modal, build panel, floating tip).

    Uses fast pixel-signature gating first so normal open-world HUD frames cost <3ms with zero OCR calls.
    """
    arr = _to_rgb_native(img)
    geom = _geom_from_array(arr)
    hud = hud_state_fn(arr)

    if hud["loading"]:
        return {"anomaly": "loading", "action": "wait", "hud": hud}

    if hud["confirm_dialog"]:
        return _classify_confirm_dialog(arr, hud, use_ocr, ocr_roi_fn, is_ocr_available_fn)

    if not hud["in_world_hud"]:
        for checker in (_detect_revive_screen, _detect_tutorial_modal, _detect_build_panel):
            hit = checker(arr, geom, hud, use_ocr, ocr_roi_fn, is_ocr_available_fn)
            if hit is not None:
                return hit
    else:
        hit = _detect_floating_tip(arr, geom, hud, use_ocr, ocr_roi_fn, is_ocr_available_fn)
        if hit is not None:
            return hit

    return {"anomaly": "normal", "action": "none", "hud": hud}


__all__ = [
    "MAP_UI_EXCLUSION_BOXES",
    "_classify_interact_text",
    "_detect_map_red_bosses",
    "_in_ui_exclusion",
    "_interact_labels",
    "_parse_material_ratio",
    "_parse_meters",
    "detect_floating_markers",
    "detect_screen_anomaly",
    "detect_world_map_pois",
    "read_interact_prompt",
]
