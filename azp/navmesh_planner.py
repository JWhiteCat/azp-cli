"""Pure 2.5D EDT clearance, effective cost grid, A*/Dijkstra search, push-through cut & smoothing.

Uses only NumPy and ``azp._compat`` with zero Win32/macOS I/O imports.
"""
from __future__ import annotations

import heapq
import math
import time
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ._compat import ndimage
from .navmesh_bake import (
    TERRAIN_BOSS,
    TERRAIN_FOG,
    TERRAIN_RUINS,
    TERRAIN_UI,
    TERRAIN_WATER,
    rasterize_nogo_mask,
)
from .navmesh_memory import ObstacleMemory, ObstacleRecord, PortalEdge

# 8-connected grid neighbor offsets (dx, dy, step_len)
NEIGHBORS_8: Tuple[Tuple[int, int, float], ...] = (
    (1, 0, 1.0),
    (-1, 0, 1.0),
    (0, 1, 1.0),
    (0, -1, 1.0),
    (1, 1, 1.41421356),
    (1, -1, 1.41421356),
    (-1, 1, 1.41421356),
    (-1, -1, 1.41421356),
)


def obstacle_disc_mask(
    obs: ObstacleRecord,
    gh: int,
    gw: int,
    cell_size: int,
    min_r_cells: float = 1.5,
) -> np.ndarray:
    """Rasterize a circular obstacle record onto a boolean [gh, gw] grid."""
    yy, xx = np.ogrid[0:gh, 0:gw]
    cs = float(cell_size)
    ocx = obs.x / cs - 0.5
    ocy = obs.y / cs - 0.5
    r_cells = max(min_r_cells, obs.radius / cs)
    return ((xx - ocx) ** 2 + (yy - ocy) ** 2) <= (r_cells * r_cells)


def compute_clearance_field(
    terrain_class: np.ndarray,
    memory: ObstacleMemory,
    gh: int,
    gw: int,
    cell_size: int,
    mode: str = "ground",
    ignore_push_through: bool = True,
    extra_ignore_indices: Optional[Sequence[int]] = None,
    nogo_mask: Optional[np.ndarray] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """Compute EDT clearance field (in map px, capped at 72.0) and blocked mask."""
    ignore_set = set(extra_ignore_indices) if extra_ignore_indices is not None else set()
    if nogo_mask is None:
        nogo_mask = rasterize_nogo_mask(memory.nogo_zones, gh, gw, cell_size, mode=mode)

    if mode == "fly":
        blocked = (
            (terrain_class == TERRAIN_UI)
            | (terrain_class == TERRAIN_BOSS)
            | nogo_mask
        )
    else:
        blocked = (
            (terrain_class == TERRAIN_WATER)
            | (terrain_class == TERRAIN_BOSS)
            | (terrain_class == TERRAIN_UI)
            | (terrain_class == TERRAIN_RUINS)
            | nogo_mask
        )
        yy, xx = np.ogrid[0:gh, 0:gw]
        cs = float(cell_size)
        for idx, obs in enumerate(memory.obstacles):
            if ignore_push_through and obs.push_through:
                continue
            if idx in ignore_set:
                continue
            if obs.penalty < 15.0:
                continue
            ocx = obs.x / cs - 0.5
            ocy = obs.y / cs - 0.5
            r_cells = max(1.5, obs.radius / cs)
            blocked |= ((xx - ocx) ** 2 + (yy - ocy) ** 2) <= (r_cells * r_cells)

    if not np.any(blocked):
        clearance = np.full((gh, gw), 72.0, dtype=np.float32)
    else:
        dist_cells = ndimage.distance_transform_edt(~blocked)
        clearance = np.minimum(72.0, dist_cells * float(cell_size)).astype(np.float32)
    return clearance, blocked


def effective_cost_grid(
    base_cost: np.ndarray,
    terrain_class: np.ndarray,
    memory: ObstacleMemory,
    gh: int,
    gw: int,
    cell_size: int,
    mode: str = "ground",
    clearance_weight: float = 1.0,
    ignore_obstacle_indices: Optional[Sequence[int]] = None,
    nogo_mask: Optional[np.ndarray] = None,
    clearance_fn: Optional[Callable[..., Tuple[np.ndarray, np.ndarray]]] = None,
) -> np.ndarray:
    """Combine static 2.5D base costs with live ObstacleMemory, NoGoZones, and EDT PriceField."""
    ignore_set = set(ignore_obstacle_indices) if ignore_obstacle_indices is not None else set()
    if nogo_mask is None:
        nogo_mask = rasterize_nogo_mask(memory.nogo_zones, gh, gw, cell_size, mode=mode)

    if mode == "fly":
        # In flight mode, water/slopes/ground ruins are freely traversable; only avoid UI, boss & 'all' nogo
        grid = np.full_like(base_cost, 1.0, dtype=np.float32)
        grid[terrain_class == TERRAIN_FOG] = 1.6
        grid[terrain_class == TERRAIN_BOSS] = 18.0
        grid[terrain_class == TERRAIN_UI] = 50.0
        if np.any(nogo_mask):
            grid[nogo_mask] = 1e5
        return grid

    grid = base_cost.copy()
    yy, xx = np.ogrid[0:gh, 0:gw]
    cs = float(cell_size)

    # Apply proven passable trail discounts first
    for tr in memory.trails:
        tcx = tr.x / cs - 0.5
        tcy = tr.y / cs - 0.5
        r_cells = max(1.0, tr.radius / cs)
        d2 = (xx - tcx) ** 2 + (yy - tcy) ** 2
        mask = d2 <= r_cells * r_cells
        if np.any(mask):
            # Never discount water/boss/UI into free ground
            safe = (
                mask
                & (terrain_class != TERRAIN_WATER)
                & (terrain_class != TERRAIN_BOSS)
                & (terrain_class != TERRAIN_UI)
            )
            grid[safe] = np.maximum(0.85, grid[safe] * float(tr.discount))

    # Stamp learned online obstacles with smooth radial falloff (skipping push_through & ignored)
    for idx, obs in enumerate(memory.obstacles):
        if obs.push_through or idx in ignore_set:
            continue
        ocx = obs.x / cs - 0.5
        ocy = obs.y / cs - 0.5
        r_cells = max(1.5, obs.radius / cs)
        d2 = (xx - ocx) ** 2 + (yy - ocy) ** 2
        mask = d2 <= r_cells * r_cells
        if np.any(mask):
            falloff = 1.0 - np.sqrt(d2[mask]) / (r_cells + 1e-6)
            grid[mask] += float(obs.penalty) * (0.35 + 0.65 * falloff)

    # Apply MaaEnd-inspired PriceField clearance multiplier on narrow non-blocked ground cells
    if clearance_weight > 0.0:
        if clearance_fn is not None:
            clr, blocked = clearance_fn(
                mode="ground",
                ignore_push_through=True,
                extra_ignore_indices=ignore_obstacle_indices,
            )
        else:
            clr, blocked = compute_clearance_field(
                terrain_class,
                memory,
                gh,
                gw,
                cell_size,
                mode="ground",
                ignore_push_through=True,
                extra_ignore_indices=ignore_obstacle_indices,
                nogo_mask=nogo_mask,
            )
        clr_wide = 36.0
        clr_narrow = 6.0
        narrow_free = (~blocked) & (clr < clr_wide)
        if np.any(narrow_free):
            clamped = np.clip(clr[narrow_free], clr_narrow, clr_wide)
            mult = 1.0 + float(clearance_weight) * (clr_wide / clamped - 1.0) * 0.55
            grid[narrow_free] *= mult

    if np.any(nogo_mask):
        grid[nogo_mask] = 1e5

    return grid


def _build_portal_adj(
    portals: Sequence[PortalEdge],
    impassable: np.ndarray,
    px_to_cell: Callable[[float, float], Tuple[int, int]],
    gw: int,
    gh: int,
    *,
    expand_3x3: bool = False,
) -> Dict[Tuple[int, int], List[Tuple[int, int, float, PortalEdge]]]:
    """Index directed 3D portal edges by passable source grid cells."""
    portal_adj: Dict[Tuple[int, int], List[Tuple[int, int, float, PortalEdge]]] = {}
    offsets = (-1, 0, 1) if expand_3x3 else (0,)
    for p in portals:
        psx, psy = px_to_cell(p.src_x, p.src_y)
        pdx, pdy = px_to_cell(p.dst_x, p.dst_y)
        if impassable[pdy, pdx]:
            continue
        if not expand_3x3:
            portal_adj.setdefault((psx, psy), []).append((pdx, pdy, float(p.cost), p))
            continue
        for ox in offsets:
            for oy in offsets:
                nx, ny = psx + ox, psy + oy
                if 0 <= nx < gw and 0 <= ny < gh and not impassable[ny, nx]:
                    portal_adj.setdefault((nx, ny), []).append((pdx, pdy, float(p.cost), p))
    return portal_adj


def _grid_shortest_path(
    start_cell: Tuple[int, int],
    goal_cell: Tuple[int, int],
    cost_grid: np.ndarray,
    impassable: np.ndarray,
    portal_adj: Dict[Tuple[int, int], List[Tuple[int, int, float, PortalEdge]]],
    *,
    heuristic_scale: float = 0.0,
    prevent_corner_cut: bool = False,
    track_portals: bool = False,
) -> Tuple[
    bool,
    Dict[Tuple[int, int], float],
    Dict[Tuple[int, int], Tuple[int, int]],
    Dict[Tuple[int, int], PortalEdge],
]:
    """Shared 8-connected + directed-portal shortest-path search (Dijkstra when heuristic_scale==0, else A*)."""
    gh, gw = cost_grid.shape[:2]
    sx, sy = start_cell
    gx, gy = goal_cell
    h_scale = float(heuristic_scale)

    def _h(x: int, y: int) -> float:
        if h_scale <= 0.0:
            return 0.0
        dx = abs(x - gx)
        dy = abs(y - gy)
        return h_scale * (max(dx, dy) + 0.41421356 * min(dx, dy))

    g_score: Dict[Tuple[int, int], float] = {start_cell: 0.0}
    came_from: Dict[Tuple[int, int], Tuple[int, int]] = {}
    used_portal: Dict[Tuple[int, int], PortalEdge] = {}
    open_heap: List[Tuple[float, int, Tuple[int, int]]] = [(_h(sx, sy), 0, start_cell)]
    closed: set[Tuple[int, int]] = set()
    push_seq = 1
    found = False

    while open_heap:
        _, _, cur = heapq.heappop(open_heap)
        if cur in closed:
            continue
        if cur == goal_cell:
            found = True
            break
        closed.add(cur)
        cx, cy = cur
        cur_g = g_score[cur]

        for dx, dy, step_len in NEIGHBORS_8:
            nx, ny = cx + dx, cy + dy
            if nx < 0 or nx >= gw or ny < 0 or ny >= gh:
                continue
            if impassable[ny, nx]:
                continue
            # Prevent diagonal corner-cutting across 1-cell nogo walls
            if prevent_corner_cut and dx != 0 and dy != 0 and impassable[cy, nx] and impassable[ny, cx]:
                continue
            nxt = (nx, ny)
            if nxt in closed:
                continue
            step_cost = step_len * 0.5 * (float(cost_grid[cy, cx]) + float(cost_grid[ny, nx]))
            ng = cur_g + step_cost
            if ng < g_score.get(nxt, 1e18):
                g_score[nxt] = ng
                came_from[nxt] = cur
                if track_portals and nxt in used_portal:
                    del used_portal[nxt]
                heapq.heappush(open_heap, (ng + _h(nx, ny), push_seq, nxt))
                push_seq += 1

        if cur in portal_adj:
            for pdx, pdy, pcost, pedge in portal_adj[cur]:
                nxt = (pdx, pdy)
                if nxt in closed:
                    continue
                ng = cur_g + pcost
                if ng < g_score.get(nxt, 1e18):
                    g_score[nxt] = ng
                    came_from[nxt] = cur
                    if track_portals:
                        used_portal[nxt] = pedge
                    heapq.heappush(open_heap, (ng + _h(pdx, pdy), push_seq, nxt))
                    push_seq += 1

    return found, g_score, came_from, used_portal


def find_push_through_obstacles(
    terrain_class: np.ndarray,
    memory: ObstacleMemory,
    gh: int,
    gw: int,
    cell_size: int,
    start_cell: Tuple[int, int],
    goal_cell: Tuple[int, int],
    nogo_mask: np.ndarray,
    px_to_cell: Callable[[float, float], Tuple[int, int]],
) -> List[int]:
    """Detect if active online obstacles completely sever ground connectivity and return a minimal cut subset."""
    active_obs = [
        (idx, obs)
        for idx, obs in enumerate(memory.obstacles)
        if not obs.push_through and obs.penalty >= 15.0
    ]
    if not active_obs:
        return []

    sx, sy = start_cell
    gx, gy = goal_cell
    hard_terrain = (
        (terrain_class == TERRAIN_WATER)
        | (terrain_class == TERRAIN_BOSS)
        | (terrain_class == TERRAIN_UI)
        | (terrain_class == TERRAIN_RUINS)
        | nogo_mask
    )
    base_walkable = ~hard_terrain
    if not (base_walkable[sy, sx] and base_walkable[gy, gx]):
        return []

    struct8 = np.ones((3, 3), dtype=np.int8)

    def _connected(walkable_mask: np.ndarray) -> bool:
        if not (walkable_mask[sy, sx] and walkable_mask[gy, gx]):
            return False
        lbl, _ = ndimage.label(walkable_mask, structure=struct8)
        ls = int(lbl[sy, sx])
        lg = int(lbl[gy, gx])
        if ls == 0 or lg == 0:
            return False
        if ls == lg:
            return True
        if not memory.portals:
            return False
        adj: Dict[int, List[int]] = {}
        for p in memory.portals:
            psx, psy = px_to_cell(p.src_x, p.src_y)
            pdx, pdy = px_to_cell(p.dst_x, p.dst_y)
            u = int(lbl[psy, psx])
            v = int(lbl[pdy, pdx])
            if u > 0 and v > 0 and u != v:
                adj.setdefault(u, []).append(v)
        seen = {ls}
        stack = [ls]
        while stack:
            cur = stack.pop()
            for nxt in adj.get(cur, ()):
                if nxt == lg:
                    return True
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return False

    # If static terrain alone already disconnects start & goal, online obstacles did not cause the cut
    if not _connected(base_walkable):
        return []

    obs_masks: Dict[int, np.ndarray] = {
        idx: obstacle_disc_mask(obs, gh, gw, cell_size) for idx, obs in active_obs
    }
    all_obs_mask = np.zeros((gh, gw), dtype=bool)
    for m in obs_masks.values():
        all_obs_mask |= m

    # If an obstacle-free walkable ground path exists, do NOT push through
    if _connected(base_walkable & (~all_obs_mask)):
        return []

    # Online obstacles sealed the only viable corridor: find path crossing minimal obstacles
    pen_grid = np.ones((gh, gw), dtype=np.float32)
    for idx, obs in active_obs:
        pen_grid[obs_masks[idx]] += 200.0 + float(obs.penalty)

    impassable = ~base_walkable
    portal_adj = _build_portal_adj(memory.portals, impassable, px_to_cell, gw, gh, expand_3x3=False)
    found, _, parent, _ = _grid_shortest_path(
        start_cell,
        goal_cell,
        pen_grid,
        impassable,
        portal_adj,
        heuristic_scale=0.0,
        prevent_corner_cut=False,
        track_portals=False,
    )
    if not found:
        return []

    touched: set[int] = set()
    node = (gx, gy)
    while True:
        nx, ny = node
        for idx, _ in active_obs:
            if obs_masks[idx][ny, nx]:
                touched.add(idx)
        if node == (sx, sy):
            break
        node = parent[node]

    # Greedily prune to minimal subset whose removal restores connectivity
    selected = sorted(touched, key=lambda i: memory.obstacles[i].penalty, reverse=True)
    kept_set = set(selected)
    for cand in selected:
        trial_keep = kept_set - {cand}
        rem_mask = np.zeros((gh, gw), dtype=bool)
        for idx, _ in active_obs:
            if idx not in trial_keep:
                rem_mask |= obs_masks[idx]
        if _connected(base_walkable & (~rem_mask)):
            kept_set = trial_keep

    return sorted(kept_set)


def line_cost_ok(
    a: Tuple[int, int],
    b: Tuple[int, int],
    grid: np.ndarray,
    orig_segment_cost: float,
    gw: int,
    gh: int,
    clearance_grid: Optional[np.ndarray] = None,
    min_orig_clr: float = 0.0,
    impassable: Optional[np.ndarray] = None,
) -> bool:
    """Check whether chord a -> b has acceptable cost, avoids spikes/nogo, and preserves corridor clearance."""
    x0, y0 = a
    x1, y1 = b
    steps = max(abs(x1 - x0), abs(y1 - y0))
    if steps <= 1:
        return True
    sample_steps = steps * 2
    xs = np.linspace(x0, x1, sample_steps + 1)
    ys = np.linspace(y0, y1, sample_steps + 1)
    xi = np.clip(np.round(xs).astype(int), 0, gw - 1)
    yi = np.clip(np.round(ys).astype(int), 0, gh - 1)
    if impassable is not None and np.any(impassable[yi, xi]):
        return False
    if clearance_grid is not None and min_orig_clr > 0.0:
        chord_min_clr = float(np.min(clearance_grid[yi, xi]))
        req_clr = min(12.0, 0.75 * min_orig_clr)
        if chord_min_clr < req_clr - 1e-3:
            return False
    vals = grid[yi, xi]
    # Reject shortcuts crossing any water/boss/UI/obstacle cell spike
    if float(vals.max()) > max(float(grid[y0, x0]), float(grid[y1, x1]), 5.5) * 1.35 and float(vals.max()) >= 8.5:
        return False
    step_dist = math.hypot(x1 - x0, y1 - y0) / sample_steps
    line_cost = float(np.sum(0.5 * (vals[:-1] + vals[1:]) * step_dist))
    # Allow a gentle smoothing budget so gentle curving roads don't shatter into dozens of tiny micro-legs
    return line_cost <= orig_segment_cost * 1.12 + 0.65


def smooth_cell_indices(
    raw_cells: List[Tuple[int, int]],
    grid: np.ndarray,
    protected: set[int],
    gw: int,
    gh: int,
    clearance_grid: Optional[np.ndarray] = None,
    impassable: Optional[np.ndarray] = None,
) -> List[int]:
    """Cost- and clearance-aware string-pulling over raw A* cell indices."""
    cum = [0.0]
    for i in range(1, len(raw_cells)):
        x0, y0 = raw_cells[i - 1]
        x1, y1 = raw_cells[i]
        d = math.hypot(x1 - x0, y1 - y0)
        cum.append(cum[-1] + d * 0.5 * (float(grid[y0, x0]) + float(grid[y1, x1])))
    raw_clr = [float(clearance_grid[y, x]) for x, y in raw_cells] if clearance_grid is not None else None

    kept = [0]
    i = 0
    n = len(raw_cells)
    while i < n - 1:
        if i in protected and (i + 1) in protected:
            kept.append(i + 1)
            i += 1
            continue
        # Limit single smoothed leg length to ~180 map px (~30 cells) for reliable compass tracking
        max_j = min(n - 1, i + 30)
        best_j = i + 1
        for j in range(max_j, i + 1, -1):
            # Do not skip over a protected portal node
            if any(p in protected for p in range(i + 1, j)):
                continue
            min_orig_clr = min(raw_clr[i : j + 1]) if raw_clr is not None else 0.0
            if line_cost_ok(
                raw_cells[i],
                raw_cells[j],
                grid,
                cum[j] - cum[i],
                gw,
                gh,
                clearance_grid=clearance_grid,
                min_orig_clr=min_orig_clr,
                impassable=impassable,
            ):
                best_j = j
                break
        kept.append(best_j)
        i = best_j
    return kept


def waypoints_to_segments(
    waypoints: Sequence[Sequence[float]],
    actions_per_seg: Optional[Sequence[str]] = None,
    min_leg_px: float = 24.0,
    waypoint_clearances: Optional[Sequence[float]] = None,
    px_per_sec: float = 34.0,
) -> List[Dict[str, object]]:
    """Convert smoothed waypoints into compass segments with MaaEnd corner commit distances."""
    # Merge consecutive tiny non-portal road bends (< min_leg_px with turn <= 50 deg) so nav-goto
    # doesn't waste leg budgets on 5-15px zigzags.
    pts = [[float(p[0]), float(p[1])] for p in waypoints]
    acts = [
        (actions_per_seg[i] if (actions_per_seg and i < len(actions_per_seg)) else "move")
        for i in range(max(0, len(pts) - 1))
    ]
    has_clrs = waypoint_clearances is not None and len(waypoint_clearances) == len(pts)
    clrs = [float(c) for c in waypoint_clearances] if has_clrs else []  # type: ignore[union-attr]
    seg_min_clrs: List[float] = [
        (min(clrs[i], clrs[i + 1]) if has_clrs else 18.0)
        for i in range(max(0, len(pts) - 1))
    ]

    if len(pts) >= 3 and min_leg_px > 0:
        merged_pts = [pts[0]]
        merged_acts: List[str] = []
        merged_seg_clrs: List[float] = []
        pending_clr = clrs[0] if has_clrs else 18.0
        i = 0
        while i < len(acts):
            cur_a = acts[i]
            p0 = merged_pts[-1]
            p1 = pts[i + 1]
            d1 = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
            step_clr = min(pending_clr, clrs[i + 1]) if has_clrs else 18.0
            if (
                d1 < min_leg_px
                and i + 1 < len(acts)
                and cur_a == acts[i + 1]
                and cur_a in ("move", "fly")
            ):
                p2 = pts[i + 2]
                b1 = (math.degrees(math.atan2(p1[0] - p0[0], -(p1[1] - p0[1]))) + 360.0) % 360.0
                b2 = (math.degrees(math.atan2(p2[0] - p1[0], -(p2[1] - p1[1]))) + 360.0) % 360.0
                diff = abs((b2 - b1 + 180.0) % 360.0 - 180.0)
                if diff <= 52.0:
                    # Skip intermediate micro-bend p1, preserving tightest clearance encountered
                    pending_clr = step_clr
                    i += 1
                    continue
            merged_pts.append(p1)
            merged_acts.append(cur_a)
            merged_seg_clrs.append(step_clr)
            pending_clr = clrs[i + 1] if has_clrs else 18.0
            i += 1
        pts = merged_pts
        acts = merged_acts
        seg_min_clrs = merged_seg_clrs

    n_segs = max(0, len(pts) - 1)
    bearings: List[float] = []
    dists: List[float] = []
    for idx in range(n_segs):
        dx = pts[idx + 1][0] - pts[idx][0]
        dy = pts[idx + 1][1] - pts[idx][1]
        dists.append(math.hypot(dx, dy))
        bearings.append((math.degrees(math.atan2(dx, -dy)) + 360.0) % 360.0)

    base_commit = 28.0
    segs: List[Dict[str, object]] = []
    for idx in range(n_segs):
        x0, y0 = pts[idx]
        x1, y1 = pts[idx + 1]
        dist = dists[idx]
        bearing = bearings[idx]
        act = acts[idx] if idx < len(acts) else "move"
        est_sec = max(0.5, dist / max(1.0, px_per_sec))
        corridor_clr = seg_min_clrs[idx] if idx < len(seg_min_clrs) else 18.0
        if idx + 1 < n_segs:
            turn_deg = abs((bearings[idx + 1] - bearing + 180.0) % 360.0 - 180.0)
        else:
            turn_deg = 0.0
        # MaaEnd corner_commit_distance: cap early corner-cut by clearance / sin(turn / 2)
        sin_half = math.sin(math.radians(turn_deg * 0.5))
        if sin_half <= 1e-6:
            commit_dist = base_commit
        elif corridor_clr <= 0.0:
            commit_dist = 0.0
        else:
            commit_dist = min(base_commit, corridor_clr / sin_half)
            # Floor to 0.1 px so rounding never exceeds clearance / sin(turn / 2)
            commit_dist = math.floor(commit_dist * 10.0) / 10.0
        arrive_r = max(12.0, min(28.0, corridor_clr))
        segs.append(
            {
                "from": [round(x0, 1), round(y0, 1)],
                "to": [round(x1, 1), round(y1, 1)],
                "dist_px": round(dist, 1),
                "bearing_deg": round(bearing, 1),
                "est_sec": round(est_sec, 2),
                "action": act,
                "corridor_clearance_px": round(corridor_clr, 1),
                "turn_deg": round(turn_deg, 1),
                "commit_dist_px": round(commit_dist, 1),
                "arrive_radius_px": round(arrive_r, 1),
                "narrow_corridor": bool(corridor_clr < 16.0),
            }
        )
    return segs


def find_path(
    cmap,
    start_xy: Tuple[float, float],
    goal_xy: Tuple[float, float],
    mode: str = "ground",
    smooth: bool = True,
    clearance_weight: float = 1.0,
    allow_push_through: bool = True,
) -> Dict[str, object]:
    """Compute an optimal 8-connected A* path with NoGoZones, EDT clearance, push-through & string-pulling."""
    t0 = time.perf_counter()

    # Hard reject endpoints inside active static No-Go zones (never fallback)
    start_nogo = cmap.point_in_nogo(start_xy[0], start_xy[1], mode=mode)
    if start_nogo is not None:
        return {
            "ok": False,
            "mode": mode,
            "error": "start_in_nogo",
            "nogo_id": start_nogo.id,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    goal_nogo = cmap.point_in_nogo(goal_xy[0], goal_xy[1], mode=mode)
    if goal_nogo is not None:
        return {
            "ok": False,
            "mode": mode,
            "error": "goal_in_nogo",
            "nogo_id": goal_nogo.id,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    sx, sy = cmap.px_to_cell(*start_xy)
    gx, gy = cmap.px_to_cell(*goal_xy)
    nogo_mask = cmap._rasterize_nogo_mask(mode=mode)

    if (sx, sy) == (gx, gy):
        clr_grid, _ = cmap.compute_clearance_field(mode=mode)
        c0 = round(float(clr_grid[sy, sx]), 1)
        dist0 = round(math.hypot(goal_xy[0] - start_xy[0], goal_xy[1] - start_xy[1]), 1)
        return {
            "ok": True,
            "mode": mode,
            "waypoints": [[round(start_xy[0], 1), round(start_xy[1], 1)], [round(goal_xy[0], 1), round(goal_xy[1], 1)]],
            "clearance_px": [c0, c0],
            "min_clearance_px": c0,
            "push_through_used": False,
            "push_through_obstacles": [],
            "raw_cells": 1,
            "total_cost": 0.0,
            "total_px": dist0,
            "est_sec": 0.0,
            "segments": [],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # Anti-deadlock push-through check when online obstacles seal the only viable ground corridor
    push_through_indices: List[int] = []
    if mode != "fly" and allow_push_through:
        push_through_indices = cmap._find_push_through_obstacles((sx, sy), (gx, gy), nogo_mask)

    grid = cmap.effective_cost_grid(
        mode=mode,
        clearance_weight=clearance_weight,
        ignore_obstacle_indices=push_through_indices or None,
    )
    clearance_grid, _ = cmap.compute_clearance_field(
        mode=mode,
        ignore_push_through=True,
        extra_ignore_indices=push_through_indices or None,
    )

    # Active NoGoZones are strictly impassable in A* (ensure valid endpoints aren't aliased out)
    impassable = nogo_mask.copy()
    impassable[sy, sx] = False
    impassable[gy, gx] = False

    # Index 3D portal edges by source cell (expanded to 3x3 neighborhood so paths easily enter portals)
    portal_adj = _build_portal_adj(
        cmap.memory.portals,
        impassable,
        cmap.px_to_cell,
        cmap.gw,
        cmap.gh,
        expand_3x3=True,
    )

    passable_vals = grid[~impassable]
    min_cell_cost = float(np.min(passable_vals)) if passable_vals.size > 0 else 1.0
    start_node = (sx, sy)
    goal_node = (gx, gy)

    found, g_score, came_from, used_portal = _grid_shortest_path(
        start_node,
        goal_node,
        grid,
        impassable,
        portal_adj,
        heuristic_scale=min_cell_cost,
        prevent_corner_cut=True,
        track_portals=True,
    )
    if not found:
        return {
            "ok": False,
            "mode": mode,
            "error": "no_path",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # Reconstruct cell path
    raw_cells: List[Tuple[int, int]] = []
    node = goal_node
    while node != start_node:
        raw_cells.append(node)
        node = came_from[node]
    raw_cells.append(start_node)
    raw_cells.reverse()

    # Identify portal indices so string-pulling never deletes a portal jump
    portal_indices: set[int] = set()
    portal_map: Dict[int, PortalEdge] = {}
    for idx in range(1, len(raw_cells)):
        if raw_cells[idx] in used_portal:
            portal_indices.add(idx - 1)
            portal_indices.add(idx)
            portal_map[idx] = used_portal[raw_cells[idx]]

    if smooth and len(raw_cells) > 2:
        kept_indices = cmap._smooth_cell_indices(
            raw_cells,
            grid,
            portal_indices,
            clearance_grid=clearance_grid,
            impassable=impassable,
        )
    else:
        kept_indices = list(range(len(raw_cells)))

    waypoints: List[List[float]] = []
    waypoint_clearances: List[float] = []
    actions_per_seg: List[str] = []
    for k_pos, idx in enumerate(kept_indices):
        if idx == 0:
            wx, wy = start_xy
        elif idx == len(raw_cells) - 1:
            wx, wy = goal_xy
        else:
            wx, wy = cmap.cell_to_px(*raw_cells[idx])
        waypoints.append([round(float(wx), 1), round(float(wy), 1)])
        wcx, wcy = cmap.px_to_cell(wx, wy)
        waypoint_clearances.append(round(float(clearance_grid[wcy, wcx]), 1))
        if k_pos > 0:
            act = portal_map[idx].action if idx in portal_map else ("fly" if mode == "fly" else "move")
            actions_per_seg.append(act)

    segments = cmap.waypoints_to_segments(
        waypoints,
        actions_per_seg,
        waypoint_clearances=waypoint_clearances,
    )
    push_through_obs_info = [
        {
            "index": int(idx),
            "x": round(float(cmap.memory.obstacles[idx].x), 1),
            "y": round(float(cmap.memory.obstacles[idx].y), 1),
            "radius": round(float(cmap.memory.obstacles[idx].radius), 1),
            "reason": cmap.memory.obstacles[idx].reason,
        }
        for idx in push_through_indices
    ]
    min_clr = round(min(waypoint_clearances), 1) if waypoint_clearances else 0.0
    return {
        "ok": True,
        "mode": mode,
        "waypoints": waypoints,
        "clearance_px": waypoint_clearances,
        "min_clearance_px": min_clr,
        "push_through_used": bool(push_through_indices),
        "push_through_obstacles": push_through_obs_info,
        "raw_cells": len(raw_cells),
        "total_cost": round(float(g_score[goal_node]), 2),
        "total_px": round(sum(s["dist_px"] for s in segments), 1),
        "est_sec": round(sum(s["est_sec"] for s in segments), 2),
        "segments": segments,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


__all__ = [
    "NEIGHBORS_8",
    "_build_portal_adj",
    "_grid_shortest_path",
    "compute_clearance_field",
    "effective_cost_grid",
    "find_path",
    "find_push_through_obstacles",
    "line_cost_ok",
    "obstacle_disc_mask",
    "smooth_cell_indices",
    "waypoints_to_segments",
]
