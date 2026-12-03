"""Pure anchor-aware minimap-to-world-map localization and 2.5D costmap debug overlay rendering.

Uses only NumPy, PIL, ``azp._compat``, ``azp.coords``, ``azp.minimap``, and ``azp.vision``
with zero Win32/macOS I/O imports.
"""
from __future__ import annotations

import math
import os
from typing import Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
from PIL import Image, ImageDraw

from ._compat import ndimage, signal
from .coords import CanvasGeometry
from .minimap import MM_CX, MM_CY
from .navmesh_bake import (
    TERRAIN_BOSS,
    TERRAIN_FOG,
    TERRAIN_ROAD,
    TERRAIN_RUINS,
    TERRAIN_SLOPE,
    TERRAIN_UI,
    TERRAIN_WATER,
)
from .vision import to_rgb_1080, to_rgb_array


def _build_minimap_valid_mask(mm: np.ndarray, r_mm: int, low_res: bool) -> Tuple[np.ndarray, np.ndarray]:
    """Build circular minimap terrain mask excluding center arrow, bright white POIs, and vivid blue icons.

    Ported from AzurAssistant's ``TerrainDetailMatcher.Query`` HSV/bright exclusion with morphological
    dilation and a coastal/water fallback so large water bodies never empty the valid terrain ring.
    """
    yy, xx = np.ogrid[-r_mm:r_mm, -r_mm:r_mm]
    d2 = xx * xx + yy * yy
    ring = (d2 <= (r_mm - 4) ** 2) & (d2 >= 18 ** 2)

    r = mm[:, :, 0]
    g = mm[:, :, 1]
    b = mm[:, :, 2]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    diff = mx - mn

    if low_res:
        bright = (r > 188.0) & (g > 192.0) & (b > 192.0) & (diff < 55.0)
    else:
        bright = (r > 205.0) & (g > 205.0) & (b > 205.0)

    # OpenCV-compatible HSV hue in [0, 180) and saturation in [0, 1]:
    # vivid blue/cyan overlays (quest lotus, teleport nodes, pins) sit in H=[87..144], S>=113/255.
    sat = np.where(mx > 0.0, diff / (mx + 1e-6), 0.0)
    hue = np.zeros_like(mx)
    m_g = (diff > 0.0) & (mx == g)
    m_b = (diff > 0.0) & (mx == b)
    hue[m_g] = 30.0 * (((b[m_g] - r[m_g]) / diff[m_g]) + 2.0)
    hue[m_b] = 30.0 * (((r[m_b] - g[m_b]) / diff[m_b]) + 4.0)
    blue_icon = (hue >= 87.0) & (hue <= 144.0) & (sat >= (113.0 / 255.0))

    ring_count = int(ring.sum())
    excl_full = ndimage.binary_dilation(bright | blue_icon, iterations=2)
    valid = ring & (~excl_full)
    if int(valid.sum()) < int(ring_count * 0.25):
        # Coastal/lake frames can have vivid water; fall back to bright-only exclusion.
        valid = ring & (~ndimage.binary_dilation(bright, iterations=2))
    if int(valid.sum()) < int(ring_count * 0.15):
        valid = ring & (~bright)
    return ring, valid


def _dog_contrast(arr_2d: np.ndarray, sigma_fine: float = 0.8, sigma_coarse: float = 3.2) -> np.ndarray:
    """Difference-of-Gaussians local terrain contrast invariant to day/night & global exposure shifts."""
    return ndimage.gaussian_filter(arr_2d, sigma=sigma_fine) - ndimage.gaussian_filter(arr_2d, sigma=sigma_coarse)


def _parabolic_offset(left: float, center: float, right: float) -> float:
    """3-point quadratic sub-pixel peak offset clamped to [-0.5, 0.5]."""
    denom = left - 2.0 * center + right
    if denom >= -1e-8 or not (math.isfinite(left) and math.isfinite(right) and math.isfinite(center)):
        return 0.0
    return max(-0.5, min(0.5, 0.5 * (left - right) / denom))


def _verify_split_halves(
    s_feat: np.ndarray,
    s_sq: np.ndarray,
    t_zero: np.ndarray,
    mask: np.ndarray,
    inv_mask: Optional[np.ndarray],
    px: int,
    py: int,
    *,
    min_half_score: float = 0.25,
    max_err_px: float = 16.0,
) -> Tuple[bool, Optional[float]]:
    """Verify that two disjoint opposite halves of the minimap independently agree on ``(px, py)``.

    Ported from AzurAssistant's ``ConfirmIndependentHalves`` / ``VerifyTrackedRegions``: splits the
    circular mask along X (left/right) and Y (top/bottom) with a central gap so a single edge or icon
    cannot vote twice. Returns ``(verified, best_mean_err_full_px)``.
    """
    ts = int(mask.shape[0])
    gap = max(2, ts // 14)
    hy_idx, hx_idx = np.ogrid[:ts, :ts]
    mid = ts * 0.5
    best_err: Optional[float] = None

    for divide_x in (True, False):
        axis = (hx_idx - mid) if divide_x else (hy_idx - mid)
        m1 = mask & (axis < -gap)
        m2 = mask & (axis >= gap)
        if int(m1.sum()) < 25 or int(m2.sum()) < 25:
            continue

        half_ok = True
        errs: List[float] = []
        for mh in (m1, m2):
            vals = t_zero[mh]
            th = np.where(mh, t_zero - float(vals.mean()), 0.0)
            tn = float(np.sqrt(np.sum(th * th)))
            if tn < 1e-4:
                half_ok = False
                break
            num = signal.fftconvolve(s_feat, th[::-1, ::-1], mode="valid")
            min_energy = max(1.0, float(mh.sum()))
            den = (
                np.sqrt(np.maximum(min_energy, signal.fftconvolve(s_sq, mh.astype(np.float32)[::-1, ::-1], mode="valid")))
                * tn
            )
            hncc = np.clip(num / den, -1.0, 1.0)
            if inv_mask is not None:
                hncc = np.where(inv_mask, -1.0, hncc)
            hidx = int(np.argmax(hncc))
            hpy, hpx = divmod(hidx, hncc.shape[1])
            hscore = float(hncc[hpy, hpx])
            # Convert half-res pixel offset to full 1920x1080 map pixels
            err_full = 2.0 * math.hypot(hpx - px, hpy - py)
            errs.append(err_full)
            if hscore < min_half_score or err_full > max_err_px:
                half_ok = False

        if len(errs) == 2:
            mean_err = 0.5 * (errs[0] + errs[1])
            if best_err is None or mean_err < best_err:
                best_err = mean_err
            if half_ok:
                return True, mean_err

    return False, best_err


def localize_minimap(
    cmap,
    world_frame: Union[str, os.PathLike[str], Image.Image, np.ndarray],
    hint_xy: Optional[Tuple[float, float]] = None,
    search_radius_px: float = 240.0,
    scale_candidates: Sequence[float] = (0.38, 0.45, 0.55, 0.65, 0.78, 0.92),
    *,
    min_confidence: float = 0.28,
    min_margin: float = 0.06,
    verify_halves: bool = True,
) -> Dict[str, object]:
    """Estimate player (x, y) on ``cmap`` by matching the circular minimap terrain.

    Uses responsive top-left ``CanvasGeometry`` mapping (exact identity on 1920x1080), masks out
    the central player arrow plus bright white & vivid blue icons with morphological dilation,
    matches symmetric Difference-of-Gaussians (DoG) local terrain contrast at half resolution with
    3-point parabolic sub-pixel refinement, and guards against false positives using secondary-peak
    margin suppression and independent split-half verification.
    """
    if cmap.map_rgb_small is None:
        return {"ok": False, "error": "map_rgb_small_missing"}

    if isinstance(world_frame, (str, os.PathLike)):
        with Image.open(world_frame) as opened:
            arr = to_rgb_array(opened)
    else:
        arr = to_rgb_array(world_frame)

    h, w = arr.shape[:2]
    low_res = w <= 1360
    geom = CanvasGeometry(width=w, height=h, rect_x=0.0, rect_y=0.0, rect_w=float(w), rect_h=float(h))
    r_mm = 64
    x1_mm, y1_mm, x2_mm, y2_mm = geom.map_box(
        MM_CX - r_mm,
        MM_CY - r_mm,
        MM_CX + r_mm,
        MM_CY + r_mm,
        anchor="tl",
    )
    crop = arr[y1_mm:y2_mm, x1_mm:x2_mm]
    if crop.size == 0:
        return {"ok": False, "error": "minimap_missing"}
    if crop.shape[:2] == (2 * r_mm, 2 * r_mm):
        mm = crop.astype(np.float32)
    else:
        mm = np.asarray(
            Image.fromarray(crop).resize((2 * r_mm, 2 * r_mm), Image.Resampling.BILINEAR),
            dtype=np.float32,
        )

    ring, valid_base = _build_minimap_valid_mask(mm, r_mm, low_res=low_res)

    # Search ROI on 1/2-scale world map (960x540)
    mh, mw = cmap.map_rgb_small.shape[:2]
    if hint_xy is not None:
        hx, hy = hint_xy[0] * 0.5, hint_xy[1] * 0.5
        rad = search_radius_px * 0.5
        x1 = max(0, int(hx - rad))
        y1 = max(0, int(hy - rad))
        x2 = min(mw, int(hx + rad))
        y2 = min(mh, int(hy + rad))
    else:
        x1, y1, x2, y2 = 0, 0, mw, mh

    search_rgb = cmap.map_rgb_small[y1:y2, x1:x2].astype(np.float32)
    # Use green + blue channels (strongest land/road/water contrast, invariant to golden icons)
    # with symmetric DoG local terrain contrast.
    s_base = 0.55 * search_rgb[:, :, 1] + 0.45 * search_rgb[:, :, 2]
    s_feat = _dog_contrast(s_base)
    s_sq = s_feat * s_feat

    # Detect whether minimap itself is mostly dark unexplored fog
    mm_dark_ratio = float(((mm[:, :, 0] < 45) & (mm[:, :, 1] < 45) & (mm[:, :, 2] < 45))[ring].mean())
    exclude_fog = mm_dark_ratio < 0.45

    candidates: List[Dict[str, object]] = []
    for sc in scale_candidates:
        ts = max(24, int(round(mm.shape[0] * sc)))
        if ts >= search_rgb.shape[0] - 4 or ts >= search_rgb.shape[1] - 4:
            continue
        tpl_rgb = np.asarray(
            Image.fromarray(mm.astype(np.uint8)).resize((ts, ts), Image.Resampling.BILINEAR),
            dtype=np.float32,
        )
        mask = (
            np.asarray(
                Image.fromarray((valid_base.astype(np.uint8) * 255)).resize((ts, ts), Image.Resampling.NEAREST),
                dtype=np.float32,
            )
            > 127.0
        )
        if int(mask.sum()) < 80:
            continue
        t_base = 0.55 * tpl_rgb[:, :, 1] + 0.45 * tpl_rgb[:, :, 2]
        t_feat = _dog_contrast(t_base)
        t_mean = float(t_feat[mask].mean())
        t_zero = np.where(mask, t_feat - t_mean, 0.0)
        t_norm = float(np.sqrt(np.sum(t_zero * t_zero)))
        if t_norm < 1e-4:
            continue

        num = signal.fftconvolve(s_feat, t_zero[::-1, ::-1], mode="valid")
        min_energy = max(1.0, float(mask.sum()))
        den = (
            np.sqrt(np.maximum(min_energy, signal.fftconvolve(s_sq, mask.astype(np.float32)[::-1, ::-1], mode="valid")))
            * t_norm
        )
        ncc = np.clip(num / den, -1.0, 1.0)
        # Mask out candidate centers landing inside UI overlays or unexplored black fog
        nh, nw = ncc.shape
        cxs = np.clip(((x1 + np.arange(nw) + ts * 0.5) * 2.0 / cmap.cell_size).astype(np.int32), 0, cmap.gw - 1)
        cys = np.clip(((y1 + np.arange(nh) + ts * 0.5) * 2.0 / cmap.cell_size).astype(np.int32), 0, cmap.gh - 1)
        tc_grid = cmap.terrain_class[np.ix_(cys, cxs)]
        invalid = tc_grid == TERRAIN_UI
        if exclude_fog:
            invalid = invalid | (tc_grid == TERRAIN_FOG)
        inv_mask = invalid if not np.all(invalid) else None
        if inv_mask is not None:
            ncc = np.where(inv_mask, -1.0, ncc)

        idx = int(np.argmax(ncc))
        py, px = divmod(idx, nw)
        score = float(ncc[py, px])

        # 3-point quadratic sub-pixel interpolation around the correlation peak
        dx = 0.0
        dy = 0.0
        if 0 < px < nw - 1:
            dx = _parabolic_offset(float(ncc[py, px - 1]), score, float(ncc[py, px + 1]))
        if 0 < py < nh - 1:
            dy = _parabolic_offset(float(ncc[py - 1, px]), score, float(ncc[py + 1, px]))

        # Secondary-peak suppression outside the primary peak neighborhood
        exc = min(max(5, ts // 4), max(2, min(nh, nw) // 3))
        ncc_alt = ncc.copy()
        ncc_alt[max(0, py - exc) : min(nh, py + exc + 1), max(0, px - exc) : min(nw, px + exc + 1)] = -2.0
        valid_alt = ncc_alt > -1.5
        second_best = float(ncc_alt[valid_alt].max()) if np.any(valid_alt) else 0.0
        peak_margin = score - second_best

        # Center in full 1920x1080 coordinates
        cx_full = (x1 + px + dx + ts * 0.5) * 2.0
        cy_full = (y1 + py + dy + ts * 0.5) * 2.0
        candidates.append(
            {
                "score": score,
                "second_best": second_best,
                "peak_margin": peak_margin,
                "rank": score + 0.6 * max(0.0, peak_margin),
                "scale": float(sc),
                "xy": (cx_full, cy_full),
                "px": px,
                "py": py,
                "t_zero": t_zero,
                "mask": mask,
                "inv_mask": inv_mask,
            }
        )

    if not candidates:
        return {
            "ok": False,
            "x": 0.0,
            "y": 0.0,
            "confidence": -1.0,
            "second_best": -1.0,
            "peak_margin": 0.0,
            "matched_scale": 0.55,
            "halves_verified": False,
            "halves_err_px": None,
            "rejected_reason": "no_valid_candidates",
        }

    # Rank candidates by distinctiveness (score + peak_margin bonus) so a spurious low-margin peak at
    # a tiny scale cannot shadow a crisp, isolated match at the true scale.
    candidates.sort(key=lambda c: float(c["rank"]), reverse=True)

    chosen = candidates[0]
    halves_verified = False
    halves_err_px: Optional[float] = None

    if verify_halves:
        # Check up to the top 2 ranked scale candidates; prefer the first one whose disjoint halves agree.
        first_eval: Optional[Tuple[bool, Optional[float]]] = None
        for idx_c, cand in enumerate(candidates[:2]):
            if float(cand["score"]) < min_confidence or float(cand["peak_margin"]) < min_margin:
                if idx_c == 0:
                    first_eval = (False, None)
                continue
            h_ok, h_err = _verify_split_halves(
                s_feat,
                s_sq,
                cand["t_zero"],  # type: ignore[arg-type]
                cand["mask"],  # type: ignore[arg-type]
                cand["inv_mask"],  # type: ignore[arg-type]
                int(cand["px"]),
                int(cand["py"]),
            )
            if idx_c == 0:
                first_eval = (h_ok, h_err)
            if h_ok:
                chosen = cand
                halves_verified = True
                halves_err_px = h_err
                break
        if not halves_verified and first_eval is not None:
            halves_verified, halves_err_px = first_eval

    best_score = float(chosen["score"])
    second_best = float(chosen["second_best"])
    peak_margin = float(chosen["peak_margin"])
    best_xy = chosen["xy"]  # type: ignore[assignment]
    best_scale = float(chosen["scale"])

    rejected_reason: Optional[str] = None
    if best_score < min_confidence:
        rejected_reason = "low_confidence"
    elif peak_margin < min_margin:
        rejected_reason = "ambiguous_peak"
    elif verify_halves and halves_err_px is not None and not halves_verified:
        rejected_reason = "halves_disagree"

    return {
        "ok": rejected_reason is None,
        "x": round(float(best_xy[0]), 1),
        "y": round(float(best_xy[1]), 1),
        "confidence": round(best_score, 3),
        "second_best": round(second_best, 3),
        "peak_margin": round(peak_margin, 3),
        "matched_scale": best_scale,
        "halves_verified": halves_verified,
        "halves_err_px": round(halves_err_px, 1) if halves_err_px is not None else None,
        "rejected_reason": rejected_reason,
    }


def render_debug_overlay(
    cmap,
    base_image: Optional[Image.Image] = None,
    path_result: Optional[Dict[str, object]] = None,
    mode: str = "ground",
    out_path: Optional[str] = None,
    show_clearance: bool = False,
    actual_track: Optional[Sequence[Sequence[float]]] = None,
) -> Image.Image:
    """Render color-coded 2.5D costmap + obstacle memory + NoGoZones + optional clearance & tracks."""
    if base_image is not None:
        canvas = Image.fromarray(to_rgb_1080(base_image)).convert("RGBA")
    elif cmap.map_rgb_small is not None:
        canvas = (
            Image.fromarray(cmap.map_rgb_small)
            .resize((cmap.width, cmap.height), Image.Resampling.BILINEAR)
            .convert("RGBA")
        )
    else:
        canvas = Image.new("RGBA", (cmap.width, cmap.height), (20, 24, 28, 255))

    # Optional subtle EDT clearance tint (cyan/green for wide corridors)
    if show_clearance:
        clr, blocked = cmap.compute_clearance_field(mode=mode)
        clr_ov = np.zeros((cmap.gh, cmap.gw, 4), dtype=np.uint8)
        norm = np.clip(clr / 72.0, 0.0, 1.0)
        free = ~blocked
        clr_ov[free, 0] = 35
        clr_ov[free, 1] = 225
        clr_ov[free, 2] = 185
        clr_ov[free, 3] = (norm[free] * 85.0).astype(np.uint8)
        clr_img = Image.fromarray(clr_ov, mode="RGBA").resize((cmap.width, cmap.height), Image.Resampling.BILINEAR)
        canvas = Image.alpha_composite(canvas, clr_img)

    # Build RGBA terrain overlay at grid resolution then upscale cleanly
    ov = np.zeros((cmap.gh, cmap.gw, 4), dtype=np.uint8)
    eff_no_clr = cmap.effective_cost_grid(mode=mode, clearance_weight=0.0)
    nogo_mask = cmap._rasterize_nogo_mask(mode=mode)

    ov[cmap.terrain_class == TERRAIN_ROAD] = (120, 255, 210, 95)     # Mint cyan = fast road
    ov[cmap.terrain_class == TERRAIN_SLOPE] = (255, 165, 40, 105)    # Orange = steep contour slope
    ov[cmap.terrain_class == TERRAIN_RUINS] = (185, 130, 255, 115)   # Purple = ruins/walls
    ov[cmap.terrain_class == TERRAIN_WATER] = (30, 125, 255, 125)    # Blue = water
    ov[cmap.terrain_class == TERRAIN_BOSS] = (255, 45, 55, 135)      # Red = boss danger zone
    ov[cmap.terrain_class == TERRAIN_FOG] = (60, 60, 70, 80)         # Dim gray = fog
    # Highlight learned active online obstacle delta in vivid magenta (excluding nogo)
    delta = eff_no_clr - cmap.base_cost
    ov[(delta > 3.0) & (~nogo_mask)] = (255, 40, 220, 175)

    ov_img = Image.fromarray(ov, mode="RGBA").resize((cmap.width, cmap.height), Image.Resampling.NEAREST)
    canvas = Image.alpha_composite(canvas, ov_img)

    # Draw static No-Go zones on a separate RGBA layer for proper semi-transparent compositing
    if cmap.memory.nogo_zones:
        nogo_ov = Image.new("RGBA", (cmap.width, cmap.height), (0, 0, 0, 0))
        ndraw = ImageDraw.Draw(nogo_ov)
        for z in cmap.memory.nogo_zones:
            if len(z.points) < 3:
                continue
            poly_pts = [(float(p[0]), float(p[1])) for p in z.points]
            fill_col = (220, 30, 30, 110) if z.mode == "all" else (235, 55, 45, 85)
            ndraw.polygon(poly_pts, fill=fill_col)
            ndraw.line(poly_pts + [poly_pts[0]], fill=(255, 45, 45, 245), width=3)
        canvas = Image.alpha_composite(canvas, nogo_ov)

    # Subtle clearance circles around path waypoints when show_clearance=True
    if (
        show_clearance
        and path_result
        and path_result.get("ok")
        and path_result.get("waypoints")
        and path_result.get("clearance_px")
    ):
        wps = path_result["waypoints"]
        clrs = path_result["clearance_px"]
        if len(wps) == len(clrs):  # type: ignore[arg-type]
            circ_ov = Image.new("RGBA", (cmap.width, cmap.height), (0, 0, 0, 0))
            cdraw = ImageDraw.Draw(circ_ov)
            for wp, cr in zip(wps, clrs):  # type: ignore[arg-type]
                wx, wy = float(wp[0]), float(wp[1])
                rad = float(cr)
                if rad >= 2.0:
                    cdraw.ellipse([wx - rad, wy - rad, wx + rad, wy + rad], outline=(90, 245, 220, 145), width=1)
            canvas = Image.alpha_composite(canvas, circ_ov)

    draw = ImageDraw.Draw(canvas)

    # Draw learned trails (lime), active obstacles (magenta) vs push_through (muted gray), portals (cyan)
    for tr in cmap.memory.trails:
        r = tr.radius
        draw.ellipse([tr.x - r, tr.y - r, tr.x + r, tr.y + r], outline=(100, 255, 100, 200), width=2)
    for obs in cmap.memory.obstacles:
        r = obs.radius
        if obs.push_through:
            draw.ellipse([obs.x - r, obs.y - r, obs.x + r, obs.y + r], outline=(160, 165, 170, 205), width=2)
        else:
            draw.ellipse([obs.x - r, obs.y - r, obs.x + r, obs.y + r], outline=(255, 40, 220, 240), width=3)
    for p in cmap.memory.portals:
        draw.line([p.src_x, p.src_y, p.dst_x, p.dst_y], fill=(0, 240, 255, 240), width=3)

    # Draw planned A* path
    if path_result and path_result.get("ok") and path_result.get("waypoints"):
        wps = path_result["waypoints"]
        pts = [(float(p[0]), float(p[1])) for p in wps]  # type: ignore[index]
        if len(pts) >= 2:
            draw.line(pts, fill=(255, 245, 40, 255), width=5)
        for idx, (wx, wy) in enumerate(pts):
            col = (50, 255, 90, 255) if idx == 0 else ((255, 70, 70, 255) if idx == len(pts) - 1 else (255, 235, 60, 255))
            rad = 8 if idx in (0, len(pts) - 1) else 5
            draw.ellipse([wx - rad, wy - rad, wx + rad, wy + rad], fill=col, outline=(15, 15, 15, 255), width=2)

    # Draw measured trajectory if provided
    if actual_track and len(actual_track) >= 2:
        tpts = [(float(p[0]), float(p[1])) for p in actual_track]
        draw.line(tpts, fill=(40, 255, 110, 255), width=3)
        for tx, ty in tpts:
            draw.ellipse([tx - 4, ty - 4, tx + 4, ty + 4], fill=(40, 255, 110, 255), outline=(10, 40, 15, 255), width=1)

    rgb = canvas.convert("RGB")
    if out_path:
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        rgb.save(out_path)
    return rgb


__all__ = [
    "localize_minimap",
    "render_debug_overlay",
]
