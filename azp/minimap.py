"""Pure offline minimap perception (POI clustering, player heading PCA, Home Ranch detection).

Uses only NumPy, PIL, ``azp.vision``, and ``azp._compat`` with zero Win32/macOS I/O imports.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional

import numpy as np

from . import vision
from ._compat import ndimage

# Minimap geometry on 1920x1080 client
MM_CX = vision.MINIMAP_CX
MM_CY = vision.MINIMAP_CY
MM_R = vision.MINIMAP_R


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


def estimate_player_heading(img) -> Optional[float]:
    """Estimate player golden arrow heading (0=North, 90=East, 180=S, 270=W) via PCA major axis + skewness.

    Using the 3rd central moment along the principal axis uniquely identifies the sharp acute nose tip
    of the chevron and avoids 135-180 deg flips onto the rear wingtips.
    """
    low_res = hasattr(img, "size") and img.size[0] <= 1360
    arr = vision.to_rgb_1080(img)
    s = 11
    sub = arr[MM_CY - s : MM_CY + s, MM_CX - s : MM_CX + s].astype(np.int16)
    # Bright golden-yellow arrow body; isolate the connected component closest to minimap center (s, s)
    # so nearby yellow fog-border lines or egg/boss icons cannot corrupt the arrow PCA.
    gold = (sub[:, :, 0] > 200) & (sub[:, :, 1] > 160) & (sub[:, :, 2] < 140)
    if low_res or int(gold.sum()) < 22:
        # On 1280x720 CloudShell H.264 streams, bright golden arrow core chroma-shifts up to B~168;
        # use yellow chroma separation (R - B > 40) to recover the full crisp arrowhead.
        gold_cloud = (
            (sub[:, :, 0] > 175)
            & (sub[:, :, 1] > 145)
            & (sub[:, :, 2] < 178)
            & ((sub[:, :, 0] - sub[:, :, 2]) > 40)
        )
        if 12 <= int(gold_cloud.sum()) <= 150:
            gold = gold_cloud
    labeled, n = ndimage.label(gold)
    if n > 1:
        best_lbl = 0
        best_d2 = 1e9
        for lbl_id in range(1, n + 1):
            ly, lx = np.where(labeled == lbl_id)
            if len(lx) < 8:
                continue
            d2 = float((lx.mean() - s) ** 2 + (ly.mean() - s) ** 2)
            if d2 < best_d2:
                best_d2 = d2
                best_lbl = lbl_id
        if best_lbl > 0:
            gold = labeled == best_lbl
    ys, xs = np.where(gold)
    if len(xs) < 12 or len(xs) > 150:
        return None
    pts = np.stack([xs, ys], axis=1).astype(np.float64)
    centered = pts - pts.mean(axis=0)
    cov = np.cov(centered.T)
    _, eigvecs = np.linalg.eigh(cov)
    major = eigvecs[:, 1]
    minor = eigvecs[:, 0]
    proj = centered @ major
    perp = centered @ minor
    # An arrowhead is always much narrower at its acute nose tip (~1.3 px std)
    # than at its flared rear wings (~2.8 px std). Comparing transverse spread on
    # each side of the centroid eliminates 180-deg flips where 3rd-moment skew is near 0.
    pos_perp = perp[proj > 0]
    neg_perp = perp[proj < 0]
    if len(pos_perp) >= 3 and len(neg_perp) >= 3:
        w_pos = float(np.std(pos_perp))
        w_neg = float(np.std(neg_perp))
        tip = major * (1.0 if w_pos < w_neg else -1.0)
    else:
        skew = float(np.mean(proj ** 3))
        tip = major * (1.0 if skew >= 0 else -1.0)
    return round((math.degrees(math.atan2(float(tip[0]), -float(tip[1]))) + 360.0) % 360.0, 1)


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
]
