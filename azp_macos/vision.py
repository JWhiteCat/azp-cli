"""Responsive Computer Vision & HUD analysis for Azur Promilia (any aspect ratio).

Integrates all upstream JWhiteCat/azp-cli v2 heuristics:
- Vertical-contrast HP bar + Q-skill/G-card slots for ground and flight HUDs
- Night dark-navy (B >= G) vs dark grass + daytime warm-cream loading detection
- Centered white confirm modal detection (离开家园 / 修复建筑)
- Home Ranch detection (is_home_ranch)
- Bottom-left UID solid opaque masking (mask_uid_image)
- Responsive Unity CanvasScaler anchor mapping for arbitrary web viewport aspect ratios.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np
from PIL import Image, ImageDraw

from .coords import TOP_HUD_RED_DOTS, CanvasGeometry

# Calibrated bottom-left UID bounding box normalized to 1440x810
UID_BOX_NORM: Tuple[float, float, float, float] = (80.0 / 1440.0, 778.0 / 810.0, 272.0 / 1440.0, 1.0)
DEFAULT_UID_MASK_COLOR: Tuple[int, int, int] = (18, 22, 26)


def to_rgb_array(img: Union[Image.Image, np.ndarray]) -> np.ndarray:
    if isinstance(img, np.ndarray):
        arr = img[:, :, :3] if img.ndim == 3 and img.shape[2] == 4 else img
        return arr.astype(np.uint8, copy=False)
    if img.mode != "RGB":
        img = img.convert("RGB")
    return np.asarray(img, dtype=np.uint8)


def _norm_arr(img: Union[Image.Image, np.ndarray]) -> np.ndarray:
    arr = to_rgb_array(img)
    if arr.shape[:2] != (1080, 1920):
        im = Image.fromarray(arr).resize((1920, 1080), Image.BILINEAR)
        return np.asarray(im, dtype=np.uint8)
    return arr


def geom_from_array(img: Union[Image.Image, np.ndarray]) -> CanvasGeometry:
    arr = to_rgb_array(img)
    h, w = arr.shape[:2]
    return CanvasGeometry(width=w, height=h, rect_x=0.0, rect_y=0.0, rect_w=float(w), rect_h=float(h))


def frame_diff(
    img1: Union[Image.Image, np.ndarray],
    img2: Union[Image.Image, np.ndarray],
    roi: Tuple[int, int, int, int] = (260, 140, 1660, 940),
) -> float:
    """Mean absolute pixel difference in a canonical 1920x1080 ROI (0..255)."""
    a = _norm_arr(img1)[roi[1] : roi[3], roi[0] : roi[2]].astype(np.int16)
    b = _norm_arr(img2)[roi[1] : roi[3], roi[0] : roi[2]].astype(np.int16)
    return float(np.mean(np.abs(a - b)))


def hp_bar_metrics(img: np.ndarray, geom: CanvasGeometry) -> Tuple[bool, float, float]:
    """Detect bottom-center HP bar with vertical contrast guard against bright cream menus."""
    x1, y1, x2, y2 = geom.map_box(830, 996, 1090, 1006, anchor="bc")
    ax1, ay1, ax2, ay2 = geom.map_box(830, 972, 1090, 988, anchor="bc")
    bx1, by1, bx2, by2 = geom.map_box(830, 1014, 1090, 1030, anchor="bc")

    strip = img[y1:y2, x1:x2]
    above = img[ay1:ay2, ax1:ax2]
    below = img[by1:by2, bx1:bx2]
    if strip.size == 0 or above.size == 0 or below.size == 0:
        return False, 0.0, 0.0

    hp_bright = float(((strip[:, :, 0] > 180) & (strip[:, :, 1] > 180) & (strip[:, :, 2] > 180)).mean())
    above_bright = float(((above[:, :, 0] > 180) & (above[:, :, 1] > 180) & (above[:, :, 2] > 180)).mean())
    below_bright = float(((below[:, :, 0] > 180) & (below[:, :, 1] > 180) & (below[:, :, 2] > 180)).mean())
    hp_contrast = float(strip.mean()) - 0.5 * (float(above.mean()) + float(below.mean()))
    valid = (hp_bright > 0.14) and (hp_contrast > 24.0) and (max(above_bright, below_bright) < 0.42)
    return valid, hp_bright, hp_contrast


def is_loading_screen(img: Union[Image.Image, np.ndarray], geom: Optional[CanvasGeometry] = None) -> Tuple[bool, Dict[str, float]]:
    """Detect solid transitions, dark-navy night tip banner (B>=G), OR daytime warm-cream banner."""
    arr = to_rgb_array(img)
    g = geom or geom_from_array(arr)
    full_mean = float(arr.mean())
    full_std = float(arr.std())
    if (full_mean < 18.0 and full_std < 25.0) or (full_mean > 235.0 and full_std < 25.0):
        return True, {"full_mean": round(full_mean, 1), "full_std": round(full_std, 1)}

    x1, y1, x2, y2 = g.map_box(80, 820, 1840, 1070, anchor="stretch")
    banner = arr[y1:y2, x1:x2]
    if banner.size == 0:
        return False, {"full_mean": round(full_mean, 1), "full_std": round(full_std, 1)}

    bot_rgb = banner.mean(axis=(0, 1))
    b_mean = float(bot_rgb.mean())
    b_std = float(banner.std())
    # Require B >= G on dark banner so dark night grass (G > B + 8) never false-triggers loading
    dark_navy = (b_mean < 42.0) and (b_std < 22.0) and (float(bot_rgb[2]) >= float(bot_rgb[1]))
    day_cream = (b_mean > 220.0) and (b_std < 22.0)
    return (dark_navy or day_cream), {
        "full_mean": round(full_mean, 1),
        "full_std": round(full_std, 1),
        "banner_mean": round(b_mean, 1),
        "banner_std": round(b_std, 1),
    }


def is_confirm_dialog(img: Union[Image.Image, np.ndarray], geom: Optional[CanvasGeometry] = None) -> bool:
    """Detect centered white modal confirmation box (e.g. 是否要离开家园? / 修复建筑)."""
    arr = to_rgb_array(img)
    g = geom or geom_from_array(arr)
    x1, y1, x2, y2 = g.map_box(520, 420, 1400, 560, anchor="center")
    dlg = arr[y1:y2, x1:x2]
    if dlg.size == 0:
        return False
    white_ratio = float(((dlg[:, :, 0] > 215) & (dlg[:, :, 1] > 215) & (dlg[:, :, 2] > 215)).mean())
    return white_ratio > 0.78


def detect_interact_prompt(img: Union[Image.Image, np.ndarray], geom: Optional[CanvasGeometry] = None) -> Tuple[bool, float]:
    """Detect active [F] interact pill (canonical: x=1145..1420, y=548..590, center-anchored)."""
    arr = to_rgb_array(img)
    g = geom or geom_from_array(arr)
    x1, y1, x2, y2 = g.map_box(1145, 548, 1420, 590, anchor="center")
    roi = arr[y1:y2, x1:x2]
    if roi.size == 0:
        return False, 0.0
    r = roi[:, :, 0].astype(np.int16)
    g_c = roi[:, :, 1].astype(np.int16)
    b = roi[:, :, 2].astype(np.int16)
    bright = (r > 205) & (g_c > 205) & (b > 205)
    spread = np.maximum(np.maximum(r, g_c), b) - np.minimum(np.minimum(r, g_c), b)
    ratio = float((bright & (spread < 26)).mean())
    return (ratio > 0.35), round(ratio, 3)


def kibo_puzzle_glow_ratio(img: np.ndarray, geom: CanvasGeometry) -> float:
    """Detect Kibo puzzle Q button gold/green aura (canonical: x=1600..1696, y=942..1038, br)."""
    x1, y1, x2, y2 = geom.map_box(1600, 942, 1696, 1038, anchor="br")
    roi = img[y1:y2, x1:x2]
    if roi.size == 0:
        return 0.0
    r = roi[:, :, 0].astype(np.int16)
    g = roi[:, :, 1].astype(np.int16)
    b = roi[:, :, 2].astype(np.int16)
    glow = ((r > 210) & (g > 215) & (b > 140)) | ((g > 220) & (r > 160) & (b < 160))
    return float(glow.mean())


def detect_kibo_puzzle_hint(img: Union[Image.Image, np.ndarray], geom: Optional[CanvasGeometry] = None) -> bool:
    """Detect Q's puzzle aura and the lower-center white Q hint badge."""
    arr = to_rgb_array(img)
    g = geom or geom_from_array(arr)
    glow = kibo_puzzle_glow_ratio(arr, g)
    if glow > 0.165:
        return True
    x1, y1, x2, y2 = g.map_box(860, 798, 888, 824, anchor="center")
    cap = arr[y1:y2, x1:x2]
    white = float((cap.min(axis=2) > 215).mean()) if cap.size else 0.0
    return bool(white > 0.30 and glow > 0.14)


def detect_enemy_hp_bars(img: np.ndarray, geom: CanvasGeometry) -> List[Dict[str, int]]:
    """Detect enemy combat red HP bars (horizontal red runs >= 36px scaled, height 3..32px)."""
    x1, y1, x2, y2 = geom.map_box(260, 80, 1540, 740, anchor="stretch")
    roi = img[y1:y2, x1:x2]
    if roi.size == 0:
        return []

    s = geom.ui_scale
    min_run = max(18, int(round(36 * s)))
    min_h = max(2, int(round(3 * s)))
    max_h = max(10, int(round(32 * s)))

    r = roi[:, :, 0].astype(np.int16)
    g = roi[:, :, 1].astype(np.int16)
    b = roi[:, :, 2].astype(np.int16)
    red = (r > 205) & (g < 72) & (b < 72) & ((r - g) > 140)

    row_segments: List[Tuple[int, int, int]] = []
    rh = red.shape[0]
    for ry in range(rh):
        row = red[ry]
        if row.sum() < min_run:
            continue
        padded = np.concatenate(([False], row, [False]))
        diffs = np.diff(padded.astype(np.int8))
        starts = np.where(diffs == 1)[0]
        ends = np.where(diffs == -1)[0]
        for st, en in zip(starts, ends):
            if (en - st) >= min_run:
                row_segments.append((ry, int(st), int(en)))

    bars: List[Dict[str, int]] = []
    for ry, st, en in row_segments:
        merged = False
        for bar in bars:
            if ry <= bar["y2"] + 2 and not (en < bar["x1"] - 6 or st > bar["x2"] + 6):
                bar["x1"] = min(bar["x1"], st)
                bar["x2"] = max(bar["x2"], en)
                bar["y2"] = max(bar["y2"], ry)
                merged = True
                break
        if not merged:
            bars.append({"x1": st, "y1": ry, "x2": en, "y2": ry})

    out: List[Dict[str, int]] = []
    for bar in bars:
        bh = bar["y2"] - bar["y1"] + 1
        bw = bar["x2"] - bar["x1"]
        if min_h <= bh <= max_h and bw >= min_run:
            out.append(
                {
                    "x": int(x1 + (bar["x1"] + bar["x2"]) // 2),
                    "y": int(y1 + (bar["y1"] + bar["y2"]) // 2),
                    "w": int(bw),
                    "h": int(bh),
                }
            )
    return out


def detect_red_dots(img: Union[Image.Image, np.ndarray], geom: Optional[CanvasGeometry] = None) -> List[str]:
    """Detect notification red dots on top HUD icons (esc, y, f1..f6, p, c)."""
    arr = to_rgb_array(img)
    g = geom or geom_from_array(arr)
    s = g.ui_scale
    rad = max(7, int(round(11 * s)))
    found: List[str] = []
    h, w = arr.shape[:2]

    for name, (rx, ry, anchor) in TOP_HUD_RED_DOTS.items():
        gx, gy = g.map_point(rx, ry, anchor=anchor)
        cx, cy = int(round(gx)), int(round(gy))
        x1, y1 = max(0, cx - rad), max(0, cy - rad)
        x2, y2 = min(w, cx + rad), min(h, cy + rad)
        patch = arr[y1:y2, x1:x2]
        if patch.size == 0:
            continue
        r = patch[:, :, 0].astype(np.int16)
        g_c = patch[:, :, 1].astype(np.int16)
        b = patch[:, :, 2].astype(np.int16)
        red = (r > 170) & ((r - g_c) > 72) & ((r - b) > 64)
        min_px = max(6, int(round(9 * s * s)))
        if int(red.sum()) >= min_px:
            found.append(name)
    return found


def minimap_bounds(geom: CanvasGeometry) -> Tuple[int, int, int]:
    """Return minimap (cx, cy, radius) in current canvas pixels."""
    cx, cy = geom.map_point(143, 121, anchor="tl")
    r = int(round(86 * geom.ui_scale))
    return (int(round(cx)), int(round(cy)), max(20, r))


def minimap_roi(img: Union[Image.Image, np.ndarray], geom: Optional[CanvasGeometry] = None) -> np.ndarray:
    arr = to_rgb_array(img)
    g = geom or geom_from_array(arr)
    x1, y1, x2, y2 = g.map_box(65, 45, 220, 198, anchor="tl")
    return arr[y1:y2, x1:x2]


def minimap_diff(img1: Union[Image.Image, np.ndarray], img2: Union[Image.Image, np.ndarray]) -> float:
    """Mean absolute pixel difference between two minimap ROIs (< 3.2 indicates stuck)."""
    m1 = minimap_roi(img1)
    m2 = minimap_roi(img2)
    if m1.shape != m2.shape or m1.size == 0:
        return 99.0
    return float(np.abs(m1.astype(np.float32) - m2.astype(np.float32)).mean())


def is_home_ranch(img: Union[Image.Image, np.ndarray], geom: Optional[CanvasGeometry] = None) -> bool:
    """Detect 星临者的家园 (Home Ranch): not loading, not open-world HUD (no Q combat slot), but minimap arrow visible."""
    arr = to_rgb_array(img)
    g = geom or geom_from_array(arr)
    st = analyze_frame(arr, g)
    if st["loading"] or st["in_world_hud"] or st["confirm_dialog"]:
        return False
    cx, cy, _ = minimap_bounds(g)
    r_arr = max(8, int(round(16 * g.ui_scale)))
    h, w = arr.shape[:2]
    patch = arr[max(0, cy - r_arr) : min(h, cy + r_arr), max(0, cx - r_arr) : min(w, cx + r_arr)]
    if patch.size == 0:
        return False
    arrow = (patch[:, :, 0] > 205) & (patch[:, :, 1] > 170) & (patch[:, :, 2] < 155)
    return int(arrow.sum()) >= 6


def mask_uid_image(
    src: Union[str, Image.Image],
    out_path: Optional[str] = None,
    color: Tuple[int, int, int] = DEFAULT_UID_MASK_COLOR,
) -> Dict[str, Any]:
    """Paint a solid opaque box over the bottom-left UID region (safe for committing screenshots)."""
    if isinstance(src, str):
        im = Image.open(src).convert("RGB")
        target_path = out_path or src
    else:
        im = src.convert("RGB")
        target_path = out_path

    w, h = im.size
    x1 = int(round(UID_BOX_NORM[0] * w))
    y1 = int(round(UID_BOX_NORM[1] * h))
    x2 = int(round(UID_BOX_NORM[2] * w))
    y2 = int(round(UID_BOX_NORM[3] * h))
    draw = ImageDraw.Draw(im)
    draw.rectangle([x1, y1, x2, y2], fill=color)

    if target_path:
        os.makedirs(os.path.dirname(os.path.abspath(target_path)), exist_ok=True)
        if target_path.lower().endswith((".jpg", ".jpeg")):
            im.save(target_path, format="JPEG", quality=92)
        else:
            im.save(target_path)

    return {
        "saved": target_path,
        "size": [w, h],
        "uid_box": [x1, y1, x2, y2],
        "color": list(color),
    }


def analyze_frame(img: Union[Image.Image, np.ndarray], geom: Optional[CanvasGeometry] = None) -> Dict[str, Any]:
    """Run full HUD + Home Ranch + confirm modal + combat + red-dot CV analysis on a game frame."""
    arr = to_rgb_array(img)
    g = geom or geom_from_array(arr)

    hp_valid, hp_r, hp_contrast = hp_bar_metrics(arr, g)
    qx1, qy1, qx2, qy2 = g.map_box(1600, 942, 1696, 1038, anchor="br")
    q_slot = arr[qy1:qy2, qx1:qx2]
    skill_std = float(q_slot.std()) if q_slot.size else 0.0
    gx1, gy1, gx2, gy2 = g.map_box(1158, 972, 1202, 1025, anchor="bc")
    gcard_slot = arr[gy1:gy2, gx1:gx2]
    gcard_std = float(gcard_slot.std()) if gcard_slot.size else 0.0

    loading, load_stats = is_loading_screen(arr, g)
    in_world_hud = (not loading) and hp_valid and (skill_std > 28.0 or gcard_std > 32.0)
    confirm_dialog = (not loading) and (not in_world_hud) and is_confirm_dialog(arr, g)

    has_f, f_r = detect_interact_prompt(arr, g)
    q_r = kibo_puzzle_glow_ratio(arr, g) if in_world_hud else 0.0
    enemies = detect_enemy_hp_bars(arr, g) if in_world_hud else []
    red_dots = detect_red_dots(arr, g) if in_world_hud else []

    # Flight keycaps use right-center and bottom-right Unity anchors. The bounded caption
    # ratios survive NPC subtitles while rejecting bright grass behind ground controls.
    cx1, cy1, cx2, cy2 = g.map_box(1812, 591, 1864, 619, anchor="mr")
    ctrl = arr[cy1:cy2, cx1:cx2]
    ctrl_white = float((ctrl.min(axis=2) > 215).mean()) if ctrl.size else 0.0
    sx1, sy1, sx2, sy2 = g.map_box(1718, 1030, 1786, 1054, anchor="br")
    hx1, hy1, hx2, hy2 = g.map_box(1814, 1030, 1882, 1054, anchor="br")
    space = arr[sy1:sy2, sx1:sx2]
    shift = arr[hy1:hy2, hx1:hx2]
    space_white = float((space.min(axis=2) > 185).mean()) if space.size else 0.0
    shift_white = float((shift.min(axis=2) > 185).mean()) if shift.size else 0.0
    is_flying = in_world_hud and (
        ctrl_white > 0.18 or (0.055 <= space_white <= 0.145 and 0.045 <= shift_white <= 0.135)
    )

    px1, py1, px2, py2 = g.map_box(830, 996, 1090, 1006, anchor="bc")
    hp = arr[py1:py2, px1:px2].astype(np.int16)
    hp_red = 0.0
    if hp.size:
        hp_red = float(((hp[:, :, 0] > 165) & (hp[:, :, 1] < 95) & (hp[:, :, 2] < 95) &
                        ((hp[:, :, 0] - hp[:, :, 1]) > 85)).mean())
    hazard_vignette = in_world_hud and not enemies and hp_red > 0.04
    enemy_rows = set()
    for bar in enemies:
        top = bar["y"] - bar["h"] // 2
        enemy_rows.update(range(top, top + bar["h"]))

    return {
        "size": [g.width, g.height],
        "ui_scale": round(g.ui_scale, 4),
        "in_world_hud": bool(in_world_hud),
        "hp_bar_ratio": round(hp_r, 3),
        "hp_contrast": round(hp_contrast, 1),
        "skill_std": round(skill_std, 1),
        "gcard_std": round(gcard_std, 1),
        "is_flying": bool(is_flying),
        "hazard_vignette": bool(hazard_vignette),
        "loading": loading,
        "loading_stats": load_stats,
        "confirm_dialog": bool(confirm_dialog),
        "interact_f": bool(has_f),
        "has_interact_f": bool(has_f),
        "interact_f_ratio": round(f_r, 3),
        "near_kibo_puzzle": bool(in_world_hud and detect_kibo_puzzle_hint(arr, g)),
        "kibo_glow_ratio": round(q_r, 3),
        "enemies": enemies,
        "enemy_count": len(enemies),
        "in_combat": len(enemies) > 0,
        "enemy_bar_rows": len(enemy_rows),
        "hp_bright_ratio": round(hp_r, 3),
        "interact_pill_ratio": round(f_r, 3),
        "red_dots": red_dots,
    }


def check_hud_state(img: Union[Image.Image, np.ndarray]) -> Dict[str, Any]:
    """Upstream-compatible alias of analyze_frame."""
    return analyze_frame(img)
