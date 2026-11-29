"""Online obstacle memory, proven trails, 3D portal edges, and static No-Go polygons.

Pure Python data structures and geometry helpers with zero Win32/macOS I/O imports.
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Sequence


@dataclass
class ObstacleRecord:
    x: float
    y: float
    radius: float = 24.0
    penalty: float = 18.0
    hits: int = 1
    reason: str = "stuck"
    updated_at: float = field(default_factory=time.time)
    push_through: bool = False


@dataclass
class TrailRecord:
    x: float
    y: float
    radius: float = 16.0
    discount: float = 0.72  # multiplier < 1.0 applied to grass/slope cells
    hits: int = 1
    updated_at: float = field(default_factory=time.time)


@dataclass
class PortalEdge:
    src_x: float
    src_y: float
    dst_x: float
    dst_y: float
    action: str = "jump"  # jump | mushroom | teleport | fly
    cost: float = 4.0
    label: str = ""


@dataclass
class NoGoZone:
    id: str
    points: List[List[float]]  # >= 3 [x, y] map px vertices
    mode: str = "ground"       # "ground" or "all"
    label: str = ""
    updated_at: float = field(default_factory=time.time)


def nogo_is_active(zone: NoGoZone, mode: str) -> bool:
    """Return True if a static NoGoZone applies to the requested travel mode."""
    return zone.mode == "all" or (mode != "fly" and zone.mode == "ground")


def point_in_polygon(x: float, y: float, polygon: Sequence[Sequence[float]]) -> bool:
    """Ray-casting point-in-polygon test (inclusive of polygon edges)."""
    n = len(polygon)
    if n < 3:
        return False
    px = float(x)
    py = float(y)
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = float(polygon[i][0]), float(polygon[i][1])
        xj, yj = float(polygon[j][0]), float(polygon[j][1])
        # Check whether point lies directly on edge (j -> i)
        dx = xi - xj
        dy = yi - yj
        seg_len2 = dx * dx + dy * dy
        if seg_len2 <= 1e-12:
            if math.hypot(px - xi, py - yi) <= 1e-9:
                return True
        else:
            cross = (px - xj) * dy - (py - yj) * dx
            if abs(cross) <= 1e-9 * math.sqrt(seg_len2):
                dot = (px - xj) * dx + (py - yj) * dy
                if -1e-9 <= dot <= seg_len2 + 1e-9:
                    return True
        if (yi > py) != (yj > py):
            x_intersect = (xj - xi) * (py - yi) / (yj - yi) + xi
            if px < x_intersect:
                inside = not inside
        j = i
    return inside


class ObstacleMemory:
    """Persistent online memory of terrain snags, proven passable trails, 3D action edges, and static no-go zones."""

    def __init__(
        self,
        obstacles: Optional[List[ObstacleRecord]] = None,
        trails: Optional[List[TrailRecord]] = None,
        portals: Optional[List[PortalEdge]] = None,
        nogo_zones: Optional[List[NoGoZone]] = None,
    ) -> None:
        self.obstacles: List[ObstacleRecord] = list(obstacles or [])
        self.trails: List[TrailRecord] = list(trails or [])
        self.portals: List[PortalEdge] = list(portals or [])
        self.nogo_zones: List[NoGoZone] = list(nogo_zones or [])

    def record_obstacle(
        self,
        x: float,
        y: float,
        radius: float = 24.0,
        penalty: float = 18.0,
        reason: str = "stuck",
        merge_dist: float = 18.0,
        max_penalty: float = 65.0,
    ) -> ObstacleRecord:
        """Record (or reinforce) an impassable/snag point learned online."""
        now = time.time()
        for obs in self.obstacles:
            if math.hypot(obs.x - x, obs.y - y) <= merge_dist:
                obs.hits += 1
                obs.x = (obs.x * (obs.hits - 1) + x) / obs.hits
                obs.y = (obs.y * (obs.hits - 1) + y) / obs.hits
                obs.radius = max(obs.radius, radius)
                obs.penalty = min(max_penalty, obs.penalty + penalty * 0.6)
                obs.reason = reason
                obs.updated_at = now
                return obs
        rec = ObstacleRecord(
            x=float(x),
            y=float(y),
            radius=float(radius),
            penalty=float(penalty),
            hits=1,
            reason=reason,
            updated_at=now,
        )
        self.obstacles.append(rec)
        return rec

    def record_passable(
        self,
        x: float,
        y: float,
        radius: float = 16.0,
        discount: float = 0.75,
        merge_dist: float = 16.0,
    ) -> TrailRecord:
        """Record a smoothly traversed point to reinforce proven safe corridors."""
        now = time.time()
        # Slightly weaken any stale obstacle right on top of a newly proven passable point
        for obs in list(self.obstacles):
            if math.hypot(obs.x - x, obs.y - y) <= max(10.0, obs.radius * 0.5):
                obs.penalty *= 0.6
                if obs.penalty < 3.0:
                    self.obstacles.remove(obs)

        for tr in self.trails:
            if math.hypot(tr.x - x, tr.y - y) <= merge_dist:
                tr.hits += 1
                tr.discount = max(0.55, min(tr.discount, discount))
                tr.updated_at = now
                return tr
        rec = TrailRecord(x=float(x), y=float(y), radius=float(radius), discount=float(discount), hits=1, updated_at=now)
        self.trails.append(rec)
        return rec

    def add_portal(
        self,
        src_x: float,
        src_y: float,
        dst_x: float,
        dst_y: float,
        action: str = "jump",
        cost: float = 4.0,
        label: str = "",
    ) -> PortalEdge:
        edge = PortalEdge(
            src_x=float(src_x),
            src_y=float(src_y),
            dst_x=float(dst_x),
            dst_y=float(dst_y),
            action=action,
            cost=float(cost),
            label=label,
        )
        self.portals.append(edge)
        return edge

    def add_nogo(
        self,
        points: Sequence[Sequence[float]],
        zone_id: str = "",
        mode: str = "ground",
        label: str = "",
    ) -> NoGoZone:
        """Add or replace a static polygon No-Go zone (requires >= 3 [x, y] vertices)."""
        pts = [[float(p[0]), float(p[1])] for p in points]
        if len(pts) < 3:
            raise ValueError(f"NoGoZone requires at least 3 polygon vertices, got {len(pts)}")
        if mode not in ("ground", "all"):
            raise ValueError(f"Invalid NoGoZone mode {mode!r}; expected 'ground' or 'all'")
        zid = str(zone_id).strip()
        if not zid:
            existing = {z.id for z in self.nogo_zones}
            k = 1
            while f"nogo_{k}" in existing:
                k += 1
            zid = f"nogo_{k}"
        zone = NoGoZone(id=zid, points=pts, mode=mode, label=str(label), updated_at=time.time())
        for idx, z in enumerate(self.nogo_zones):
            if z.id == zid:
                self.nogo_zones[idx] = zone
                return zone
        self.nogo_zones.append(zone)
        return zone

    def remove_nogo(self, zone_id: str) -> bool:
        """Remove a static No-Go zone by id. Returns True if removed."""
        for idx, z in enumerate(self.nogo_zones):
            if z.id == zone_id:
                del self.nogo_zones[idx]
                return True
        return False

    def reset_push_through(self) -> int:
        """Reset push_through=False on all learned obstacles; returns count reset."""
        count = 0
        for obs in self.obstacles:
            if obs.push_through:
                obs.push_through = False
                count += 1
        return count

    def clear(self) -> None:
        self.obstacles.clear()
        self.trails.clear()
        self.portals.clear()
        self.nogo_zones.clear()

    def to_dict(self) -> Dict[str, object]:
        return {
            "obstacles": [asdict(o) for o in self.obstacles],
            "trails": [asdict(t) for t in self.trails],
            "portals": [asdict(p) for p in self.portals],
            "nogo_zones": [asdict(z) for z in self.nogo_zones],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, object]) -> "ObstacleMemory":
        obs = [ObstacleRecord(**d) for d in data.get("obstacles", [])]  # type: ignore[arg-type]
        trs = [TrailRecord(**d) for d in data.get("trails", [])]       # type: ignore[arg-type]
        pts = [PortalEdge(**d) for d in data.get("portals", [])]       # type: ignore[arg-type]
        nogos: List[NoGoZone] = []
        for d in data.get("nogo_zones", []):  # type: ignore[union-attr]
            zd = dict(d)  # type: ignore[arg-type]
            zd["points"] = [[float(p[0]), float(p[1])] for p in zd.get("points", [])]
            nogos.append(NoGoZone(**zd))
        return cls(obstacles=obs, trails=trs, portals=pts, nogo_zones=nogos)

    def save(self, path: str) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)

    @classmethod
    def load(cls, path: str) -> "ObstacleMemory":
        if not os.path.isfile(path):
            return cls()
        with open(path, "r", encoding="utf-8") as f:
            return cls.from_dict(json.load(f))


__all__ = [
    "NoGoZone",
    "ObstacleMemory",
    "ObstacleRecord",
    "PortalEdge",
    "TrailRecord",
    "nogo_is_active",
    "point_in_polygon",
]
