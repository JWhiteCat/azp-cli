"""Pure anchor-aware minimap-to-world-map localization and 2.5D costmap debug overlay rendering.

Uses only NumPy, PIL, ``azp._compat``, ``azp.coords``, ``azp.minimap``, and ``azp.vision``
with zero Win32/macOS I/O imports.
"""
from __future__ import annotations

import os
from typing import Dict, Optional, Sequence, Tuple, Union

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


def localize_minimap(
    cmap,
    world_frame: Union[str, os.PathLike[str], Image.Image, np.ndarray],
    hint_xy: Optional[Tuple[float, float]] = None,
    search_radius_px: float = 240.0,
    scale_candidates: Sequence[float] = (0.38, 0.45, 0.55, 0.65, 0.78, 0.92),
) -> Dict[str, object]:
    """Estimate player (x, y) on ``cmap`` by matching the circular minimap terrain.

    Uses responsive top-left ``CanvasGeometry`` mapping (exact identity on 1920x1080),
    masks out the central player arrow and bright white POI icons so icons do not distort
    correlation, and matches on normalized RGB terrain structure at half resolution.
    """
    if cmap.map_rgb_small is None:
        return {"ok": False, "error": "map_rgb_small_missing"}

    if isinstance(world_frame, (str, os.PathLike)):
        with Image.open(world_frame) as opened:
            arr = to_rgb_array(opened)
    else:
        arr = to_rgb_array(world_frame)

    h, w = arr.shape[:2]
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

    # Build circular validity weight excluding center player arrow (r<18) and bright white POIs
    yy, xx = np.ogrid[-r_mm:r_mm, -r_mm:r_mm]
    d2 = xx * xx + yy * yy
    ring = (d2 <= (r_mm - 4) ** 2) & (d2 >= 18 ** 2)
    white_icon = (mm[:, :, 0] > 220) & (mm[:, :, 1] > 220) & (mm[:, :, 2] > 220)
    valid_base = ring & (~white_icon)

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
    s_feat = 0.55 * search_rgb[:, :, 1] + 0.45 * search_rgb[:, :, 2]
    s_feat = s_feat - ndimage.uniform_filter(s_feat, size=25)
    s_sq = s_feat * s_feat

    # Detect whether minimap itself is mostly dark unexplored fog
    mm_dark_ratio = float(((mm[:, :, 0] < 45) & (mm[:, :, 1] < 45) & (mm[:, :, 2] < 45))[ring].mean())
    exclude_fog = mm_dark_ratio < 0.45

    best_score = -1.0
    best_xy = (0.0, 0.0)
    best_scale = 0.55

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
        if mask.sum() < 80:
            continue
        t_feat = 0.55 * tpl_rgb[:, :, 1] + 0.45 * tpl_rgb[:, :, 2]
        t_mean = float(t_feat[mask].mean())
        t_zero = np.where(mask, t_feat - t_mean, 0.0)
        t_norm = float(np.sqrt(np.sum(t_zero * t_zero))) + 1e-6

        num = signal.fftconvolve(s_feat, t_zero[::-1, ::-1], mode="valid")
        den = (
            np.sqrt(np.maximum(1e-6, signal.fftconvolve(s_sq, mask.astype(np.float32)[::-1, ::-1], mode="valid")))
            * t_norm
        )
        ncc = num / den
        # Mask out candidate centers landing inside UI overlays or unexplored black fog
        nh, nw = ncc.shape
        cxs = np.clip(((x1 + np.arange(nw) + ts * 0.5) * 2.0 / cmap.cell_size).astype(np.int32), 0, cmap.gw - 1)
        cys = np.clip(((y1 + np.arange(nh) + ts * 0.5) * 2.0 / cmap.cell_size).astype(np.int32), 0, cmap.gh - 1)
        tc_grid = cmap.terrain_class[np.ix_(cys, cxs)]
        invalid = tc_grid == TERRAIN_UI
        if exclude_fog:
            invalid = invalid | (tc_grid == TERRAIN_FOG)
        if not np.all(invalid):
            ncc = np.where(invalid, -1.0, ncc)
        idx = int(np.argmax(ncc))
        py, px = divmod(idx, ncc.shape[1])
        score = float(ncc[py, px])
        if score > best_score:
            best_score = score
            best_scale = float(sc)
            # Center in full 1920x1080 coordinates
            cx_full = (x1 + px + ts * 0.5) * 2.0
            cy_full = (y1 + py + ts * 0.5) * 2.0
            best_xy = (cx_full, cy_full)

    return {
        "ok": best_score > 0.25,
        "x": round(best_xy[0], 1),
        "y": round(best_xy[1], 1),
        "confidence": round(best_score, 3),
        "matched_scale": best_scale,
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
