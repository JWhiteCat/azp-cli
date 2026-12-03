"""Pure offline minimap perception (POI clustering, bitmap-IoU player heading, Home Ranch detection).

Uses only NumPy, PIL, ``azp.coords``, ``azp.vision``, and ``azp._compat`` with zero Win32/macOS I/O imports.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw

from . import vision
from ._compat import ndimage
from .coords import CanvasGeometry

# Minimap geometry on 1920x1080 client
MM_CX = vision.MINIMAP_CX
MM_CY = vision.MINIMAP_CY
MM_R = vision.MINIMAP_R

# Normalized arrow silhouette bank parameters (ported from AzurAssistant ArrowOrientation)
_ARROW_NORM_SIZE = 48
_ARROW_NORM_AREA = 220.0
_POPCOUNT_LUT = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)
_ARROW_TEMPLATE_BANK: Optional[Tuple[np.ndarray, np.ndarray]] = None


def _get_arrow_template_bank() -> Tuple[np.ndarray, np.ndarray]:
    """Lazily build packed 48x48 arrow silhouette bitmasks over 180 bearings (2 deg step) x 18 shapes.

    Includes 6 width/height ratios and 3 tail-notch depths so real game chevrons and softened 720p
    silhouettes match their exact tip + tail notch without 180-degree PCA flips.
    """
    global _ARROW_TEMPLATE_BANK
    if _ARROW_TEMPLATE_BANK is not None:
        return _ARROW_TEMPLATE_BANK

    ratios = (0.45, 0.55, 0.65, 0.75, 0.85, 0.95)
    notches = (0.0, 0.15, 0.30)
    base_polys: List[List[Tuple[float, float]]] = []
    for ratio in ratios:
        for notch in notches:
            poly = [(0.0, -0.65), (-ratio / 2.0, 0.35), (0.0, 0.35 - notch), (ratio / 2.0, 0.35)]
            a2 = 0.0
            cx = 0.0
            cy = 0.0
            for idx in range(len(poly)):
                x0, y0 = poly[idx]
                x1, y1 = poly[(idx + 1) % len(poly)]
                cross = x0 * y1 - x1 * y0
                a2 += cross
                cx += (x0 + x1) * cross
                cy += (y0 + y1) * cross
            area = abs(a2) * 0.5
            cx /= 3.0 * a2
            cy /= 3.0 * a2
            scale = math.sqrt(_ARROW_NORM_AREA / area)
            base_polys.append([((x - cx) * scale, (y - cy) * scale) for x, y in poly])

    n_var = len(base_polys)
    n_bytes = (_ARROW_NORM_SIZE * _ARROW_NORM_SIZE) // 8
    packed = np.zeros((180, n_var, n_bytes), dtype=np.uint8)
    counts = np.zeros((180, n_var), dtype=np.float32)
    half = (_ARROW_NORM_SIZE - 1) / 2.0

    for angle_idx in range(180):
        rad = math.radians(angle_idx * 2.0)
        cos_a, sin_a = math.cos(rad), math.sin(rad)
        for var_idx, poly in enumerate(base_polys):
            pts = [(x * cos_a - y * sin_a + half, x * sin_a + y * cos_a + half) for x, y in poly]
            canvas = Image.new("L", (_ARROW_NORM_SIZE, _ARROW_NORM_SIZE), 0)
            ImageDraw.Draw(canvas).polygon(pts, fill=255)
            bits = np.packbits((np.asarray(canvas) > 0).ravel())
            packed[angle_idx, var_idx] = bits
            counts[angle_idx, var_idx] = float(_POPCOUNT_LUT[bits].sum())

    _ARROW_TEMPLATE_BANK = (packed, counts)
    return _ARROW_TEMPLATE_BANK


def match_arrow_orientation(
    binary_mask: np.ndarray,
    *,
    min_iou: float = 0.58,
    min_margin: float = 0.03,
) -> Tuple[Optional[float], float, float]:
    """Match a binary player-arrow mask against normalized full-chevron bitmasks.

    Returns ``(heading_deg_or_None, best_iou, margin)`` where ``0=North, 90=East, 180=South, 270=West``.
    Rejects ambiguous silhouettes whose best bearing does not clearly beat non-adjacent directions
    (> 60 deg away), preventing 180-degree heading flips.
    """
    ys, xs = np.where(binary_mask)
    area = float(len(xs))
    if area < 12.0 or area > 180.0:
        return None, 0.0, 0.0

    cx = float(xs.mean())
    cy = float(ys.mean())
    scale = math.sqrt(_ARROW_NORM_AREA / area)
    inv_s = 1.0 / scale
    half = (_ARROW_NORM_SIZE - 1) / 2.0
    tx = cx - half * inv_s
    ty = cy - half * inv_s

    src_im = Image.fromarray((np.asarray(binary_mask, dtype=np.uint8) * 255), mode="L")
    norm_im = src_im.transform(
        (_ARROW_NORM_SIZE, _ARROW_NORM_SIZE),
        Image.Transform.AFFINE,
        (inv_s, 0.0, tx, 0.0, inv_s, ty),
        resample=Image.Resampling.NEAREST,
    )
    obs_bits = np.packbits((np.asarray(norm_im) > 0).ravel())
    obs_count = float(_POPCOUNT_LUT[obs_bits].sum())
    if obs_count < 10.0:
        return None, 0.0, 0.0

    packed, counts = _get_arrow_template_bank()
    inter = _POPCOUNT_LUT[packed & obs_bits].sum(axis=2).astype(np.float32)
    iou = inter / np.maximum(1.0, obs_count + counts - inter)
    scores = iou.max(axis=1)

    best_idx = int(np.argmax(scores))
    best_score = float(scores[best_idx])
    idx_grid = np.arange(180)
    angular_bins = np.minimum(np.abs(idx_grid - best_idx), 180 - np.abs(idx_grid - best_idx))
    alt_score = float(scores[angular_bins > 30].max())
    margin = best_score - alt_score

    if best_score < min_iou or margin < min_margin:
        return None, best_score, margin

    left = float(scores[(best_idx - 1) % 180])
    right = float(scores[(best_idx + 1) % 180])
    denom = left - 2.0 * best_score + right
    offset = max(-0.5, min(0.5, 0.5 * (left - right) / denom)) if denom < -1e-8 else 0.0
    heading_deg = ((best_idx + offset) * 2.0) % 360.0
    return heading_deg, best_score, margin


def detect_minimap_pois(img) -> List[Dict[str, object]]:
    """Cluster bright white POI icons on the circular minimap (Kibo puzzles, Wumi, Star Melodies, locks).

    Adapts brightness/pixel-count thresholds automatically for 1280x720 CloudShell video captures where
    small white minimap icons soften to ~195-225 luma under H.264/bilinear scaling.
    """
    low_res = hasattr(img, "size") and img.size[0] <= 1360
    arr = vision.to_rgb_1080(img)
    r = MM_R
    sub = arr[MM_CY - r : MM_CY + r, MM_CX - r : MM_CX + r]
    yy, xx = np.ogrid[-r:r, -r:r]
    dist2 = xx * xx + yy * yy
    # Exclude center player arrow (r < 17) and outer rim icons (r > 77)
    ring = (dist2 <= (r - 9) ** 2) & (dist2 >= 17 ** 2)

    if low_res:
        sub16 = sub.astype(np.int16)
        sat = np.max(sub16, axis=2) - np.min(sub16, axis=2)
        white = ring & (sub[:, :, 0] > 185) & (sub[:, :, 1] > 190) & (sub[:, :, 2] > 190) & (sat < 55)
        # Wireframe Exploration Challenge icons over teal water are ~24-50px on 720p CloudShell,
        # while road/terrain speckles are 10-17px; min_px=22 catches both without false positives.
        min_px = 22
    else:
        white = ring & (sub[:, :, 0] > 228) & (sub[:, :, 1] > 228) & (sub[:, :, 2] > 228)
        min_px = 14
    # Dilate slightly to merge fragmented icon pixels (like padlock or bunny ears)
    merged = ndimage.binary_dilation(white, iterations=2)
    labeled, n = ndimage.label(merged)

    pois: List[Dict[str, object]] = []
    for idx in range(1, n + 1):
        comp = (labeled == idx) & white
        px = int(comp.sum())
        if px < min_px:
            continue
        ys, xs = np.where(comp)
        dx = float(xs.mean() - r)
        dy = float(ys.mean() - r)
        dist = math.hypot(dx, dy)
        # Bearing in degrees: 0=North(up), 90=East(right), 180=South(down), 270=West(left)
        bearing = (math.degrees(math.atan2(dx, -dy)) + 360.0) % 360.0

        # Check if there is a tiny vivid-green checkmark immediately bottom-right (completed challenge).
        # Require strong G-B separation (> 55) and B < 135 so teal-green forest/water terrain on the
        # minimap (e.g. Wuye Forest ~[112, 170, 158]) never falsely flags an active POI as completed.
        cx_i, cy_i = int(round(xs.mean())), int(round(ys.mean()))
        chk_roi = sub[max(0, cy_i) : min(2 * r, cy_i + 16), max(0, cx_i) : min(2 * r, cx_i + 16)].astype(np.int16)
        green_chk = int(
            (
                (chk_roi[:, :, 1] > 185)
                & (chk_roi[:, :, 1] - chk_roi[:, :, 0] > 65)
                & (chk_roi[:, :, 1] - chk_roi[:, :, 2] > 55)
                & (chk_roi[:, :, 2] < 135)
            ).sum()
        )
        completed = green_chk >= 6

        pois.append(
            {
                "dx": round(dx, 1),
                "dy": round(dy, 1),
                "dist_px": round(dist, 1),
                "bearing_deg": round(bearing, 1),
                "pixels": px,
                "completed": completed,
            }
        )

    pois.sort(key=lambda p: p["dist_px"])
    return pois


def _select_center_component(mask: np.ndarray, center: int) -> np.ndarray:
    """Keep the connected component (>= 8 px) closest to ``(center, center)``."""
    labeled, n = ndimage.label(mask)
    if n <= 1:
        return mask
    best_lbl = 0
    best_d2 = 1e9
    for lbl_id in range(1, n + 1):
        ly, lx = np.where(labeled == lbl_id)
        if len(lx) < 8:
            continue
        d2 = float((lx.mean() - center) ** 2 + (ly.mean() - center) ** 2)
        if d2 < best_d2:
            best_d2 = d2
            best_lbl = lbl_id
    return (labeled == best_lbl) if best_lbl > 0 else mask


def estimate_player_heading(img, geom: Optional[CanvasGeometry] = None) -> Optional[float]:
    """Estimate player golden/orange arrow heading (0=North, 90=East, 180=South, 270=West) via silhouette IoU.

    Tries AzurAssistant's bright-orange minimap arrow threshold (resistant to tan camp/road terrain)
    first, then falls back to golden & 720p H.264 chroma-shift thresholds, and fits the central
    connected component against normalized full-chevron bitmasks including tail notches.
    """
    rad = 12
    crop_size = 2 * rad + 1
    # Use exact minimap arrow center (144, 124) while remaining within 3px of MM_CX/MM_CY
    cx_ref = MM_CX + 1
    cy_ref = MM_CY + 3
    if geom is not None:
        arr = vision.to_rgb_array(img)
        x1, y1, x2, y2 = geom.map_box(cx_ref - rad, cy_ref - rad, cx_ref + rad + 1, cy_ref + rad + 1, anchor="tl")
        crop = arr[y1:y2, x1:x2]
        if crop.size == 0:
            return None
        if crop.shape[:2] == (crop_size, crop_size):
            sub = crop.astype(np.int16)
        else:
            sub = np.asarray(
                Image.fromarray(crop).resize((crop_size, crop_size), Image.Resampling.BILINEAR),
                dtype=np.int16,
            )
        low_res = geom.ui_scale < 0.75
    else:
        if hasattr(img, "size"):
            low_res = img.size[0] <= 1360
        elif isinstance(img, np.ndarray) and img.ndim >= 2:
            low_res = img.shape[1] <= 1360
        else:
            low_res = False
        arr = vision.to_rgb_1080(img)
        sub = arr[cy_ref - rad : cy_ref + rad + 1, cx_ref - rad : cx_ref + rad + 1].astype(np.int16)

    r_ch, g_ch, b_ch = sub[:, :, 0], sub[:, :, 1], sub[:, :, 2]
    # 1. Primary: bright orange-gold minimap arrow (captures full arrow body even over bright tan camp terrain)
    orange_mask = (
        (r_ch >= 225) & (g_ch >= 100) & (g_ch <= 240) & (b_ch <= 190) & ((r_ch - b_ch) >= 45)
    )
    # 2. Secondary: classic bright golden-yellow mask (handles softer/pale yellow arrows)
    gold_mask = (r_ch > 200) & (g_ch > 160) & (b_ch < 140)
    # 3. Tertiary: 720p CloudShell H.264 chroma-shifted yellow mask (B up to ~178)
    cloud_mask = (r_ch > 175) & (g_ch > 145) & (b_ch < 178) & ((r_ch - b_ch) > 40)

    candidates = [orange_mask, gold_mask]
    if low_res or int(gold_mask.sum()) < 22:
        candidates.append(cloud_mask)

    best_heading: Optional[float] = None
    best_rank = -1.0
    for raw_mask in candidates:
        comp = _select_center_component(raw_mask, rad)
        heading, iou, margin = match_arrow_orientation(comp)
        if heading is not None:
            # Prefer high IoU + strong directional margin; stop early on an unambiguous hit
            rank = iou + 1.5 * margin
            if rank > best_rank:
                best_rank = rank
                best_heading = heading
            if iou >= 0.70 and margin >= 0.06:
                break

    if best_heading is None:
        return None
    return round(best_heading % 360.0, 1)


def detect_minimap_quest_marker(img) -> Optional[Dict[str, object]]:
    """Detect the tracked blue/cyan lotus quest marker on the circular minimap.

    Matches both interior quest icons and outer-rim pinned quest pointers (r=10..86).
    Returns ``{dx, dy, dist_px, bearing_deg, pixels, on_rim}`` or ``None``.
    """
    arr = vision.to_rgb_1080(img)
    r = MM_R
    sub = arr[MM_CY - r : MM_CY + r, MM_CX - r : MM_CX + r].astype(np.int16)
    yy, xx = np.ogrid[-r:r, -r:r]
    dist2 = xx * xx + yy * yy
    ring = (dist2 <= (r - 2) ** 2) & (dist2 >= 10 ** 2)

    # Vivid sky-blue / cyan quest lotus (night-proof B>155, distinguished from teal water via B-R>40 + white core)
    blue = (
        ring
        & (sub[:, :, 2] > 155)
        & (sub[:, :, 1] > 125)
        & (sub[:, :, 0] < 160)
        & ((sub[:, :, 2] - sub[:, :, 0]) > 40)
    )
    merged = ndimage.binary_dilation(blue, iterations=2)
    labeled, n = ndimage.label(merged)

    best: Optional[Dict[str, object]] = None
    best_score = -1.0
    for idx in range(1, n + 1):
        comp = (labeled == idx) & blue
        px = int(comp.sum())
        if px < 22 or px > 520:
            continue
        ys, xs = np.where(comp)
        w = int(xs.max() - xs.min() + 1)
        h = int(ys.max() - ys.min() + 1)
        if w > 44 or h > 44 or w < 6 or h < 6:
            continue
        # Quest lotus has a crisp white core inside its bounding box (unlike plain blue water or Star Veins)
        patch = sub[int(ys.min()) : int(ys.max()) + 1, int(xs.min()) : int(xs.max()) + 1]
        white_core = int(((patch[:, :, 0] > 190) & (patch[:, :, 1] > 200) & (patch[:, :, 2] > 210)).sum())
        if white_core < 10:
            continue
        dx = float(xs.mean() - r)
        dy = float(ys.mean() - r)
        dist = math.hypot(dx, dy)
        bearing = (math.degrees(math.atan2(dx, -dy)) + 360.0) % 360.0
        # Strongly prefer high-white-core blue lotus components over ambient blue map icons
        score = float(white_core) * 5.0 + float(min(px, 220))
        if score > best_score:
            best_score = score
            best = {
                "dx": round(dx, 1),
                "dy": round(dy, 1),
                "dist_px": round(dist, 1),
                "bearing_deg": round(bearing, 1),
                "pixels": px,
                "white_core": white_core,
                "on_rim": dist >= 64.0,
            }
    return best


def is_home_ranch(img) -> bool:
    """Detect Home Ranch (星临者的家园): minimap player arrow visible, not loading, no combat skill bar."""
    st = vision.check_hud_state(img)
    if st["loading"] or st["in_world_hud"]:
        return False
    return estimate_player_heading(img) is not None


__all__ = [
    "MM_CX",
    "MM_CY",
    "MM_R",
    "detect_minimap_pois",
    "detect_minimap_quest_marker",
    "estimate_player_heading",
    "is_home_ranch",
    "match_arrow_orientation",
]
