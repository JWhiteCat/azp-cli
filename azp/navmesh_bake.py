"""Pure 2.5D world-map terrain baking, terrain statistics, and No-Go polygon rasterization.

Uses only NumPy, PIL, ``azp._compat``, and ``azp.vision`` with zero Win32/macOS I/O imports.
"""
from __future__ import annotations

import os
from typing import Dict, Optional, Sequence, Tuple, Union

import numpy as np
from PIL import Image, ImageDraw

from ._compat import ndimage
from .navmesh_memory import NoGoZone, nogo_is_active
from .vision import MAP_UI_EXCLUSION_BOXES as MAP_UI_BOXES
from .vision import to_rgb_1080

# Semantic terrain classes stored per grid cell
TERRAIN_ROAD = 1
TERRAIN_GRASS = 2
TERRAIN_SLOPE = 3
TERRAIN_RUINS = 4
TERRAIN_WATER = 5
TERRAIN_BOSS = 6
TERRAIN_FOG = 7
TERRAIN_UI = 8

# Default ground traversal costs per terrain class
DEFAULT_COSTS: Dict[str, float] = {
    "road": 1.0,
    "grass": 2.1,
    "slope_max_extra": 9.0,
    "ruins": 10.5,
    "fog": 5.5,
    "boss": 26.0,
    "water": 32.0,
    "ui": 50.0,
}

DEFAULT_CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "nav_cache")


def _strip_debug_gridlines(arr: np.ndarray) -> np.ndarray:
    """Remove 1px bright-yellow `--grid` overlay lines (R>210, G>210, B<90) via neighbor interpolation."""
    out = arr.copy()
    yellow = (arr[:, :, 0] > 210) & (arr[:, :, 1] > 210) & (arr[:, :, 2] < 90)
    # Detect rows/cols that have >35% pure yellow pixels (characteristic of azp snap --grid)
    row_ratio = yellow.mean(axis=1)
    col_ratio = yellow.mean(axis=0)
    bad_rows = np.where(row_ratio > 0.35)[0]
    bad_cols = np.where(col_ratio > 0.35)[0]
    h, w = arr.shape[:2]
    for r in bad_rows:
        src_r = r - 2 if r >= 2 else min(h - 1, r + 2)
        out[r, :, :] = out[src_r, :, :]
    for c in bad_cols:
        src_c = c - 2 if c >= 2 else min(w - 1, c + 2)
        out[:, c, :] = out[:, src_c, :]
    return out


def _downsample_mean(mat: np.ndarray, cell_size: int) -> np.ndarray:
    h, w = mat.shape[:2]
    gh = h // cell_size
    gw = w // cell_size
    trimmed = mat[: gh * cell_size, : gw * cell_size]
    if mat.ndim == 2:
        return trimmed.reshape(gh, cell_size, gw, cell_size).mean(axis=(1, 3))
    return trimmed.reshape(gh, cell_size, gw, cell_size, mat.shape[2]).mean(axis=(1, 3))


def bake_costmap_arrays(
    img: Union[str, os.PathLike[str], Image.Image, np.ndarray],
    cell_size: int = 6,
    costs: Optional[Dict[str, float]] = None,
) -> Tuple[int, int, int, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Bake a 1920x1080 world-map screenshot into 2.5D costmap grid arrays.

    Returns ``(width, height, cell_size, base_cost, terrain_class, slope_map, map_rgb_small)``.
    """
    cfg = dict(DEFAULT_COSTS)
    if costs:
        cfg.update(costs)

    arr = _strip_debug_gridlines(to_rgb_1080(img))
    h, w = arr.shape[:2]
    r = arr[:, :, 0].astype(np.int16)
    g = arr[:, :, 1].astype(np.int16)
    b = arr[:, :, 2].astype(np.int16)

    # 1. Semantic pixel masks calibrated on real Azur Promilia world maps
    ui_mask = np.zeros((h, w), dtype=bool)
    for x1, y1, x2, y2 in MAP_UI_BOXES:
        ui_mask[y1:y2, x1:x2] = True

    # Unexplored fog (very dark near-black interior)
    fog_mask = (r < 44) & (g < 44) & (b < 44) & (~ui_mask)
    fog_mask = ndimage.binary_closing(fog_mask, iterations=3)

    # Water bodies: deep sea, rivers, light-blue lakes (cyan/blue dominant over red)
    water_mask = (b > r + 24) & (g > r + 12) & (b > 72) & (~fog_mask) & (~ui_mask)
    water_mask = ndimage.binary_opening(water_mask, iterations=1)
    water_mask = ndimage.binary_closing(water_mask, iterations=2)

    # Red World Boss markers (e.g. Lv.30 铁鬃霸主, Lv.35 角斗斯) -> expand safety bubble
    boss_core = (r > 180) & ((r - g) > 70) & ((r - b) > 70) & (~ui_mask)
    boss_core = ndimage.binary_opening(boss_core, iterations=1)
    # Keep only clusters large enough to be real boss icons (>= 60 px)
    lbl, n_lbl = ndimage.label(boss_core)
    boss_filtered = np.zeros_like(boss_core)
    if n_lbl > 0:
        counts = ndimage.sum(boss_core, lbl, range(1, n_lbl + 1))
        for idx, cnt in enumerate(counts, start=1):
            if cnt >= 60:
                boss_filtered |= lbl == idx
    boss_mask = ndimage.binary_dilation(boss_filtered, iterations=26)

    # Dirt / stone roads: warm pale beige/cream (mean RGB ~ 164, 163, 107)
    road_mask = (
        (r > 132)
        & (g > 132)
        & (b > 72)
        & ((r - b) > 16)
        & ((g - b) > 16)
        & (np.abs(r - g) < 32)
        & (~water_mask)
        & (~fog_mask)
        & (~boss_mask)
        & (~ui_mask)
    )
    road_mask = ndimage.binary_closing(road_mask, iterations=1)

    # Graystone ruins / masonry walls (low-saturation mid-graystone clusters)
    spread = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
    mean_luma = (r + g + b) / 3.0
    ruins_mask = (
        (spread < 24)
        & (mean_luma > 75)
        & (mean_luma < 175)
        & (~road_mask)
        & (~water_mask)
        & (~fog_mask)
        & (~ui_mask)
    )
    ruins_mask = ndimage.binary_opening(ruins_mask, iterations=1)

    # 2. 2.5D topographic contour-line density (proxy for terrain slope/steep cliffs)
    # Contour lines on green terrain create crisp local intensity edges in the green channel.
    g_smooth = ndimage.gaussian_filter(arr[:, :, 1].astype(np.float32), sigma=0.9)
    gx = ndimage.sobel(g_smooth, axis=1)
    gy = ndimage.sobel(g_smooth, axis=0)
    grad_mag = np.hypot(gx, gy)
    # Only count contour edges on non-water, non-road, non-fog, non-UI terrain
    terrain_only = (~water_mask) & (~road_mask) & (~fog_mask) & (~ui_mask)
    contour_edges = ((grad_mag > 18.0) & (grad_mag < 95.0) & terrain_only).astype(np.float32)
    slope_density = ndimage.uniform_filter(contour_edges, size=19)
    # Normalize contour density to [0, 1] (empirically ~0.04 on flat grass, ~0.28+ on cliff bands)
    slope_norm = np.clip((slope_density - 0.05) / 0.25, 0.0, 1.0)

    # 3. Downsample masks & slope to navigation grid
    cs = int(cell_size)
    ui_g = _downsample_mean(ui_mask.astype(np.float32), cs) > 0.35
    fog_g = _downsample_mean(fog_mask.astype(np.float32), cs) > 0.50
    water_g = _downsample_mean(water_mask.astype(np.float32), cs) > 0.28
    boss_g = _downsample_mean(boss_mask.astype(np.float32), cs) > 0.20
    road_g = _downsample_mean(road_mask.astype(np.float32), cs) > 0.16
    ruins_g = _downsample_mean(ruins_mask.astype(np.float32), cs) > 0.32
    slope_g = _downsample_mean(slope_norm, cs).astype(np.float32)

    # Inflate water shoreline by 1 cell so ground paths hug dry land instead of slipping into rivers
    water_margin = ndimage.binary_dilation(water_g, iterations=1) & (~water_g) & (~road_g)

    gh, gw = water_g.shape
    tclass = np.full((gh, gw), TERRAIN_GRASS, dtype=np.uint8)
    base = np.full((gh, gw), cfg["grass"], dtype=np.float32)

    # Add continuous 2.5D slope cost to grass cells
    base += slope_g * cfg["slope_max_extra"]
    tclass[slope_g > 0.45] = TERRAIN_SLOPE

    # Apply semantic precedence (roads beat slope/margins; water/boss/ui beat grass)
    base[water_margin] += 4.5
    base[ruins_g] = cfg["ruins"]
    tclass[ruins_g] = TERRAIN_RUINS

    base[fog_g] = cfg["fog"]
    tclass[fog_g] = TERRAIN_FOG

    base[road_g] = cfg["road"]
    tclass[road_g] = TERRAIN_ROAD

    base[water_g] = cfg["water"]
    tclass[water_g] = TERRAIN_WATER

    base[boss_g] = np.maximum(base[boss_g], cfg["boss"])
    tclass[boss_g] = TERRAIN_BOSS

    base[ui_g] = cfg["ui"]
    tclass[ui_g] = TERRAIN_UI

    # Store a compact 1/2-scale RGB reference image (960x540) for fast minimap localization
    small_rgb = np.asarray(
        Image.fromarray(arr).resize((w // 2, h // 2), Image.Resampling.BILINEAR),
        dtype=np.uint8,
    )
    return w, h, cs, base, tclass, slope_g, small_rgb


def terrain_stats(terrain_class: np.ndarray) -> Dict[str, float]:
    """Compute percentage breakdown across semantic terrain classes."""
    total = float(terrain_class.size)
    names = {
        "road_pct": TERRAIN_ROAD,
        "grass_pct": TERRAIN_GRASS,
        "slope_pct": TERRAIN_SLOPE,
        "ruins_pct": TERRAIN_RUINS,
        "water_pct": TERRAIN_WATER,
        "boss_pct": TERRAIN_BOSS,
        "fog_pct": TERRAIN_FOG,
        "ui_pct": TERRAIN_UI,
    }
    return {k: round(100.0 * float((terrain_class == code).sum()) / total, 2) for k, code in names.items()}


def rasterize_nogo_mask(
    nogo_zones: Sequence[NoGoZone],
    gh: int,
    gw: int,
    cell_size: int,
    mode: str = "ground",
) -> np.ndarray:
    """Rasterize active static NoGoZone polygons onto a boolean [gh, gw] grid."""
    active = [z for z in nogo_zones if nogo_is_active(z, mode) and len(z.points) >= 3]
    if not active:
        return np.zeros((gh, gw), dtype=bool)
    cs = float(cell_size)
    mask_img = Image.new("L", (gw, gh), 0)
    draw = ImageDraw.Draw(mask_img)
    for z in active:
        pts = [(float(p[0]) / cs - 0.5, float(p[1]) / cs - 0.5) for p in z.points]
        before = np.asarray(mask_img, dtype=np.uint8)
        draw.polygon(pts, fill=255)
        after = np.asarray(mask_img, dtype=np.uint8)
        if not np.any(after > before):
            draw.polygon(pts, fill=255, outline=255)
    return np.asarray(mask_img, dtype=np.uint8) > 0


__all__ = [
    "DEFAULT_CACHE_DIR",
    "DEFAULT_COSTS",
    "MAP_UI_BOXES",
    "TERRAIN_BOSS",
    "TERRAIN_FOG",
    "TERRAIN_GRASS",
    "TERRAIN_ROAD",
    "TERRAIN_RUINS",
    "TERRAIN_SLOPE",
    "TERRAIN_UI",
    "TERRAIN_WATER",
    "_downsample_mean",
    "_strip_debug_gridlines",
    "bake_costmap_arrays",
    "rasterize_nogo_mask",
    "terrain_stats",
]
