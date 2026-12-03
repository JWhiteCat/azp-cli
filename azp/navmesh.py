"""2.5D world-map costmap, A* pathfinding, online obstacle memory, and minimap localization.

Thin facade delegating to pure cross-platform modules:
- ``azp.navmesh_memory``: obstacle/trail/portal/No-Go persistence & polygon geometry
- ``azp.navmesh_bake``: 2.5D terrain baking, terrain stats & No-Go rasterization
- ``azp.navmesh_planner``: EDT clearance, effective cost grid, A*, push-through & smoothing
- ``azp.navmesh_localize``: anchor-aware minimap localization & debug overlay rendering
- ``azp.navmesh_runner``: Windows closed-loop ``navigate_with_costmap``

Importing ``azp.navmesh`` performs zero Win32 imports; ``find_game_window``,
``capture_client``, and ``nav_mod`` are resolved lazily via PEP 562 ``__getattr__``
so macOS callers can safely share ``CostMap25D`` while Windows monkeypatch seams remain intact.
"""
from __future__ import annotations

import json
import os
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image

from .navmesh_bake import (
    DEFAULT_CACHE_DIR,
    DEFAULT_COSTS,
    MAP_UI_BOXES,
    TERRAIN_BOSS,
    TERRAIN_FOG,
    TERRAIN_GRASS,
    TERRAIN_ROAD,
    TERRAIN_RUINS,
    TERRAIN_SLOPE,
    TERRAIN_UI,
    TERRAIN_WATER,
    _downsample_mean,
    _strip_debug_gridlines,
    bake_costmap_arrays,
    rasterize_nogo_mask,
    terrain_stats as _terrain_stats,
)
from .navmesh_localize import (
    localize_minimap as _localize_minimap,
    render_debug_overlay as _render_debug_overlay,
)
from .navmesh_memory import (
    NoGoZone,
    ObstacleMemory,
    ObstacleRecord,
    PortalEdge,
    TrailRecord,
    nogo_is_active,
    point_in_polygon,
)
from .navmesh_planner import (
    compute_clearance_field as _compute_clearance_field,
    effective_cost_grid as _effective_cost_grid,
    find_path as _find_path,
    find_push_through_obstacles as _find_push_through_obstacles,
    line_cost_ok as _line_cost_ok,
    obstacle_disc_mask as _obstacle_disc_mask,
    smooth_cell_indices as _smooth_cell_indices,
    waypoints_to_segments as _waypoints_to_segments,
)
from .navmesh_runner import navigate_with_costmap


class CostMap25D:
    """Baked 2.5D navigation cost grid + A* pathfinder + online obstacle memory."""

    def __init__(
        self,
        name: str,
        width: int,
        height: int,
        cell_size: int,
        base_cost: np.ndarray,
        terrain_class: np.ndarray,
        slope_map: np.ndarray,
        map_rgb_small: Optional[np.ndarray] = None,
        source_image: str = "",
        px_per_sec: float = 34.0,
        memory: Optional[ObstacleMemory] = None,
    ) -> None:
        self.name = name
        self.width = int(width)
        self.height = int(height)
        self.cell_size = int(cell_size)
        self.base_cost = base_cost.astype(np.float32)
        self.terrain_class = terrain_class.astype(np.uint8)
        self.slope_map = slope_map.astype(np.float32)
        self.map_rgb_small = map_rgb_small.astype(np.uint8) if map_rgb_small is not None else None
        self.source_image = source_image
        self.px_per_sec = float(px_per_sec)
        self.memory = memory or ObstacleMemory()

    @property
    def gh(self) -> int:
        return int(self.base_cost.shape[0])

    @property
    def gw(self) -> int:
        return int(self.base_cost.shape[1])

    def px_to_cell(self, x: float, y: float) -> Tuple[int, int]:
        cx = max(0, min(self.gw - 1, int(x // self.cell_size)))
        cy = max(0, min(self.gh - 1, int(y // self.cell_size)))
        return cx, cy

    def cell_to_px(self, cx: int, cy: int) -> Tuple[float, float]:
        return (cx + 0.5) * self.cell_size, (cy + 0.5) * self.cell_size

    @classmethod
    def bake_from_image(
        cls,
        img: Image.Image,
        name: str = "sprout_valley",
        cell_size: int = 6,
        costs: Optional[Dict[str, float]] = None,
        source_image: str = "",
        px_per_sec: float = 34.0,
    ) -> "CostMap25D":
        """Bake a 1920x1080 world-map screenshot into a 2.5D semantic costmap."""
        w, h, cs, base, tclass, slope_g, small_rgb = bake_costmap_arrays(
            img,
            cell_size=cell_size,
            costs=costs,
        )
        return cls(
            name=name,
            width=w,
            height=h,
            cell_size=cs,
            base_cost=base,
            terrain_class=tclass,
            slope_map=slope_g,
            map_rgb_small=small_rgb,
            source_image=source_image,
            px_per_sec=px_per_sec,
        )

    @staticmethod
    def _nogo_is_active(zone: NoGoZone, mode: str) -> bool:
        return nogo_is_active(zone, mode)

    def point_in_nogo(self, x: float, y: float, mode: str = "ground") -> Optional[NoGoZone]:
        """Return the first active NoGoZone containing (x, y) in map px, or None."""
        for zone in self.memory.nogo_zones:
            if self._nogo_is_active(zone, mode) and point_in_polygon(x, y, zone.points):
                return zone
        return None

    def _rasterize_nogo_mask(self, mode: str = "ground") -> np.ndarray:
        """Rasterize active static NoGoZone polygons onto a boolean [gh, gw] grid."""
        return rasterize_nogo_mask(self.memory.nogo_zones, self.gh, self.gw, self.cell_size, mode=mode)

    def _obstacle_disc_mask(self, obs: ObstacleRecord, min_r_cells: float = 1.5) -> np.ndarray:
        return _obstacle_disc_mask(obs, self.gh, self.gw, self.cell_size, min_r_cells=min_r_cells)

    def compute_clearance_field(
        self,
        mode: str = "ground",
        ignore_push_through: bool = True,
        extra_ignore_indices: Optional[Sequence[int]] = None,
    ) -> Tuple[np.ndarray, np.ndarray]:
        """Compute EDT clearance field (in map px, capped at 72.0) and blocked mask."""
        return _compute_clearance_field(
            self.terrain_class,
            self.memory,
            self.gh,
            self.gw,
            self.cell_size,
            mode=mode,
            ignore_push_through=ignore_push_through,
            extra_ignore_indices=extra_ignore_indices,
            nogo_mask=self._rasterize_nogo_mask(mode=mode),
        )

    def effective_cost_grid(
        self,
        mode: str = "ground",
        clearance_weight: float = 1.0,
        ignore_obstacle_indices: Optional[Sequence[int]] = None,
    ) -> np.ndarray:
        """Combine static 2.5D base costs with live ObstacleMemory, NoGoZones, and EDT PriceField."""
        return _effective_cost_grid(
            self.base_cost,
            self.terrain_class,
            self.memory,
            self.gh,
            self.gw,
            self.cell_size,
            mode=mode,
            clearance_weight=clearance_weight,
            ignore_obstacle_indices=ignore_obstacle_indices,
            nogo_mask=self._rasterize_nogo_mask(mode=mode),
            clearance_fn=self.compute_clearance_field,
        )

    def _find_push_through_obstacles(
        self,
        start_cell: Tuple[int, int],
        goal_cell: Tuple[int, int],
        nogo_mask: np.ndarray,
    ) -> List[int]:
        """Detect if active online obstacles completely sever ground connectivity and return a minimal cut subset."""
        return _find_push_through_obstacles(
            self.terrain_class,
            self.memory,
            self.gh,
            self.gw,
            self.cell_size,
            start_cell,
            goal_cell,
            nogo_mask,
            self.px_to_cell,
        )

    def find_path(
        self,
        start_xy: Tuple[float, float],
        goal_xy: Tuple[float, float],
        mode: str = "ground",
        smooth: bool = True,
        clearance_weight: float = 1.0,
        allow_push_through: bool = True,
    ) -> Dict[str, object]:
        """Compute an optimal 8-connected A* path with NoGoZones, EDT clearance, push-through & string-pulling."""
        return _find_path(
            self,
            start_xy,
            goal_xy,
            mode=mode,
            smooth=smooth,
            clearance_weight=clearance_weight,
            allow_push_through=allow_push_through,
        )

    def _line_cost_ok(
        self,
        a: Tuple[int, int],
        b: Tuple[int, int],
        grid: np.ndarray,
        orig_segment_cost: float,
        clearance_grid: Optional[np.ndarray] = None,
        min_orig_clr: float = 0.0,
        impassable: Optional[np.ndarray] = None,
    ) -> bool:
        return _line_cost_ok(
            a,
            b,
            grid,
            orig_segment_cost,
            self.gw,
            self.gh,
            clearance_grid=clearance_grid,
            min_orig_clr=min_orig_clr,
            impassable=impassable,
        )

    def _smooth_cell_indices(
        self,
        raw_cells: List[Tuple[int, int]],
        grid: np.ndarray,
        protected: set[int],
        clearance_grid: Optional[np.ndarray] = None,
        impassable: Optional[np.ndarray] = None,
    ) -> List[int]:
        return _smooth_cell_indices(
            raw_cells,
            grid,
            protected,
            self.gw,
            self.gh,
            clearance_grid=clearance_grid,
            impassable=impassable,
        )

    def waypoints_to_segments(
        self,
        waypoints: Sequence[Sequence[float]],
        actions_per_seg: Optional[Sequence[str]] = None,
        min_leg_px: float = 24.0,
        waypoint_clearances: Optional[Sequence[float]] = None,
    ) -> List[Dict[str, object]]:
        return _waypoints_to_segments(
            waypoints,
            actions_per_seg=actions_per_seg,
            min_leg_px=min_leg_px,
            waypoint_clearances=waypoint_clearances,
            px_per_sec=self.px_per_sec,
        )

    def localize_minimap(
        self,
        world_frame: Image.Image,
        hint_xy: Optional[Tuple[float, float]] = None,
        search_radius_px: float = 240.0,
        scale_candidates: Sequence[float] = (0.38, 0.45, 0.55, 0.65, 0.78, 0.92),
        *,
        min_confidence: float = 0.28,
        min_margin: float = 0.06,
        verify_halves: bool = True,
    ) -> Dict[str, object]:
        """Estimate player (x, y) on this world map by matching the circular minimap terrain."""
        return _localize_minimap(
            self,
            world_frame,
            hint_xy=hint_xy,
            search_radius_px=search_radius_px,
            scale_candidates=scale_candidates,
            min_confidence=min_confidence,
            min_margin=min_margin,
            verify_halves=verify_halves,
        )

    def render_debug_overlay(
        self,
        base_image: Optional[Image.Image] = None,
        path_result: Optional[Dict[str, object]] = None,
        mode: str = "ground",
        out_path: Optional[str] = None,
        show_clearance: bool = False,
        actual_track: Optional[Sequence[Sequence[float]]] = None,
    ) -> Image.Image:
        """Render color-coded 2.5D costmap + obstacle memory + NoGoZones + optional clearance & tracks."""
        return _render_debug_overlay(
            self,
            base_image=base_image,
            path_result=path_result,
            mode=mode,
            out_path=out_path,
            show_clearance=show_clearance,
            actual_track=actual_track,
        )

    def save(self, cache_dir: str = DEFAULT_CACHE_DIR) -> Dict[str, str]:
        os.makedirs(cache_dir, exist_ok=True)
        npz_path = os.path.join(cache_dir, f"{self.name}.npz")
        meta_path = os.path.join(cache_dir, f"{self.name}.json")
        mem_path = os.path.join(cache_dir, f"{self.name}_memory.json")

        arrays = {
            "base_cost": self.base_cost,
            "terrain_class": self.terrain_class,
            "slope_map": self.slope_map,
        }
        if self.map_rgb_small is not None:
            arrays["map_rgb_small"] = self.map_rgb_small
        np.savez_compressed(npz_path, **arrays)

        meta = {
            "name": self.name,
            "width": self.width,
            "height": self.height,
            "cell_size": self.cell_size,
            "grid_shape": [self.gh, self.gw],
            "source_image": self.source_image,
            "px_per_sec": self.px_per_sec,
            "stats": self.terrain_stats(),
        }
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        self.memory.save(mem_path)
        return {"npz": npz_path, "meta": meta_path, "memory": mem_path}

    @classmethod
    def load(cls, name: str, cache_dir: str = DEFAULT_CACHE_DIR) -> "CostMap25D":
        npz_path = os.path.join(cache_dir, f"{name}.npz")
        meta_path = os.path.join(cache_dir, f"{name}.json")
        mem_path = os.path.join(cache_dir, f"{name}_memory.json")
        if not os.path.isfile(npz_path) or not os.path.isfile(meta_path):
            raise FileNotFoundError(f"Baked costmap {name!r} not found in {cache_dir}. Run `azp.py nav-bake` first.")
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
        data = np.load(npz_path)
        mem = ObstacleMemory.load(mem_path)
        return cls(
            name=meta["name"],
            width=meta["width"],
            height=meta["height"],
            cell_size=meta["cell_size"],
            base_cost=data["base_cost"],
            terrain_class=data["terrain_class"],
            slope_map=data["slope_map"],
            map_rgb_small=data["map_rgb_small"] if "map_rgb_small" in data else None,
            source_image=meta.get("source_image", ""),
            px_per_sec=meta.get("px_per_sec", 34.0),
            memory=mem,
        )

    def terrain_stats(self) -> Dict[str, float]:
        return _terrain_stats(self.terrain_class)


def __getattr__(name: str):
    """Lazily expose Windows-only live runner seams without importing Win32 at module load time."""
    if name == "nav_mod":
        from . import nav as _nav_mod

        globals()["nav_mod"] = _nav_mod
        return _nav_mod
    if name in ("capture_client", "find_game_window"):
        from . import win as _win_mod

        val = getattr(_win_mod, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "CostMap25D",
    "DEFAULT_CACHE_DIR",
    "DEFAULT_COSTS",
    "MAP_UI_BOXES",
    "NoGoZone",
    "ObstacleMemory",
    "ObstacleRecord",
    "PortalEdge",
    "TERRAIN_BOSS",
    "TERRAIN_FOG",
    "TERRAIN_GRASS",
    "TERRAIN_ROAD",
    "TERRAIN_RUINS",
    "TERRAIN_SLOPE",
    "TERRAIN_UI",
    "TERRAIN_WATER",
    "TrailRecord",
    "_downsample_mean",
    "_strip_debug_gridlines",
    "navigate_with_costmap",
    "point_in_polygon",
]
