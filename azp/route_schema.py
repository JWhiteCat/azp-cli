"""Pure cross-platform route JSON & atlas catalog schema loader (zero Win32 / macOS I/O imports).

Compatible with AzurAssistant route JSON files (schemaVersion 1..4) and ``maps.json`` atlas catalogs
(schemaVersion 1..2). Assets are resolved from ``--assets-dir`` or ``AZP_ROUTE_ASSETS_DIR`` so third-party
binary navigation indexes do not need to be vendored inside this repository.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import zipfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_ASSETS_DIR = "AZP_ROUTE_ASSETS_DIR"
DEFAULT_LOCAL_ASSETS_DIR = os.path.join(ROOT_DIR, "assets", "navigation")


@dataclass(frozen=True)
class RouteMapRef:
    """Identifies a map, floor, and coordinate system version."""

    id: str
    floor: int
    coordinate_version: str

    def key(self) -> Tuple[str, int, str]:
        return (self.id, self.floor, self.coordinate_version)

    def to_dict(self) -> Dict[str, object]:
        return {
            "id": self.id,
            "floor": self.floor,
            "coordinateVersion": self.coordinate_version,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, object]) -> "RouteMapRef":
        if not isinstance(data, dict):
            raise ValueError("Route map reference must be an object.")
        map_id = str(data.get("id", "")).strip()
        floor = int(data.get("floor", 0))
        coord_ver = str(data.get("coordinateVersion", "")).strip()
        if not map_id or not coord_ver:
            raise ValueError("Route map reference missing id or coordinateVersion.")
        return cls(id=map_id, floor=floor, coordinate_version=coord_ver)


@dataclass(frozen=True)
class RouteLanding:
    """Expected post-teleport landing coordinate."""

    map: RouteMapRef
    x: float
    y: float

    def to_dict(self) -> Dict[str, object]:
        return {"map": self.map.to_dict(), "x": self.x, "y": self.y}

    @classmethod
    def from_dict(cls, data: Dict[str, object]) -> "RouteLanding":
        if not isinstance(data, dict):
            raise ValueError("Route landing must be an object.")
        return cls(
            map=RouteMapRef.from_dict(data["map"]),  # type: ignore[arg-type]
            x=float(data["x"]),
            y=float(data["y"]),
        )


@dataclass(frozen=True)
class RoutePoint:
    """A single route step: either a teleport step (teleport_id set) or a ground coordinate step."""

    name: str
    x: Optional[float] = None
    y: Optional[float] = None
    map: Optional[RouteMapRef] = None
    facing_degrees: Optional[float] = None
    teleport_id: Optional[str] = None
    landing: Optional[RouteLanding] = None

    @property
    def is_teleport(self) -> bool:
        return bool(self.teleport_id)

    def to_dict(self) -> Dict[str, object]:
        out: Dict[str, object] = {"name": self.name}
        if self.x is not None:
            out["x"] = self.x
        if self.y is not None:
            out["y"] = self.y
        if self.map is not None:
            out["map"] = self.map.to_dict()
        if self.facing_degrees is not None:
            out["facingDegrees"] = self.facing_degrees
        if self.teleport_id is not None:
            out["teleportId"] = self.teleport_id
        if self.landing is not None:
            out["landing"] = self.landing.to_dict()
        return out

    @classmethod
    def from_dict(cls, data: Dict[str, object]) -> "RoutePoint":
        if not isinstance(data, dict):
            raise ValueError("Route point must be an object.")
        name = str(data.get("name", "")).strip()
        raw_x = data.get("x")
        raw_y = data.get("y")
        raw_map = data.get("map")
        raw_facing = data.get("facingDegrees")
        raw_tp = data.get("teleportId")
        raw_landing = data.get("landing")
        return cls(
            name=name,
            x=float(raw_x) if raw_x is not None else None,
            y=float(raw_y) if raw_y is not None else None,
            map=RouteMapRef.from_dict(raw_map) if raw_map is not None else None,  # type: ignore[arg-type]
            facing_degrees=float(raw_facing) if raw_facing is not None else None,
            teleport_id=str(raw_tp).strip() if raw_tp is not None else None,
            landing=RouteLanding.from_dict(raw_landing) if raw_landing is not None else None,  # type: ignore[arg-type]
        )


@dataclass(frozen=True)
class RouteDefinition:
    """Validated route file definition compatible with AzurAssistant schemaVersion 1..4."""

    schema_version: int
    name: str
    map: RouteMapRef
    points: Tuple[RoutePoint, ...]
    auto_pickup: Optional[bool] = None
    source_path: str = ""

    def to_summary(self) -> Dict[str, object]:
        teleports = sum(1 for p in self.points if p.is_teleport)
        waypoints = len(self.points) - teleports
        maps_used = sorted({p.map.id if p.map is not None else self.map.id for p in self.points})
        return {
            "name": self.name,
            "schema_version": self.schema_version,
            "start_map_id": self.map.id,
            "coordinate_version": self.map.coordinate_version,
            "auto_pickup": self.auto_pickup,
            "total_points": len(self.points),
            "teleports": teleports,
            "waypoints": waypoints,
            "maps_used": maps_used,
            "source_path": self.source_path,
        }


@dataclass(frozen=True)
class AtlasTeleport:
    """Teleport node metadata from ``maps.json``."""

    id: str
    name: str
    x: float
    y: float
    arrival_map_id: str
    arrival_radius: float = 35.0
    landing_x: Optional[float] = None
    landing_y: Optional[float] = None
    title_template: str = ""
    icon_template: str = ""
    overlap_template: Optional[str] = None


@dataclass(frozen=True)
class AtlasMap:
    """Region map metadata and offline index paths from ``maps.json``."""

    id: str
    name: str
    floor: int
    coordinate_version: str
    width: int
    height: int
    feature_file: str
    feature_sha256: str
    local_map_scale: float
    movement_scale: float
    world_template: str
    teleports: Tuple[AtlasTeleport, ...]
    landing_feature_file: Optional[str] = None
    landing_feature_sha256: Optional[str] = None
    terrain_detail_file: Optional[str] = None
    terrain_detail_sha256: Optional[str] = None

    def key(self) -> Tuple[str, int, str]:
        return (self.id, self.floor, self.coordinate_version)

    def contains_xy(self, x: float, y: float) -> bool:
        return math.isfinite(x) and math.isfinite(y) and 0.0 <= x < self.width and 0.0 <= y < self.height

    def get_teleport(self, teleport_id: str) -> Optional[AtlasTeleport]:
        for tp in self.teleports:
            if tp.id == teleport_id:
                return tp
        return None


@dataclass(frozen=True)
class AtlasCatalog:
    """Loaded ``maps.json`` atlas catalog bound to an assets directory."""

    schema_version: int
    version: str
    assets_dir: str
    maps: Tuple[AtlasMap, ...]
    _by_id: Dict[str, AtlasMap] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self._by_id:
            object.__setattr__(self, "_by_id", {m.id: m for m in self.maps})

    def get_map(self, map_id: str) -> Optional[AtlasMap]:
        return self._by_id.get(map_id)

    def resolve_ref(self, ref: RouteMapRef) -> Optional[AtlasMap]:
        m = self._by_id.get(ref.id)
        if m is not None and m.key() == ref.key():
            return m
        return None

    def resolve_file(self, filename: str) -> str:
        return os.path.join(self.assets_dir, filename)


def resolve_assets_dir(assets_dir: Optional[str] = None) -> str:
    """Resolve the navigation assets directory containing ``maps.json`` and ``*.bin`` indexes."""
    candidates: List[str] = []
    if assets_dir:
        candidates.append(os.path.abspath(assets_dir))
    env_dir = os.environ.get(ENV_ASSETS_DIR, "").strip()
    if env_dir:
        candidates.append(os.path.abspath(env_dir))
    candidates.append(DEFAULT_LOCAL_ASSETS_DIR)

    for cand in candidates:
        if os.path.isfile(os.path.join(cand, "maps.json")):
            return cand

    searched = ", ".join(candidates)
    raise FileNotFoundError(
        f"Navigation assets directory with maps.json not found (searched: {searched}). "
        f"Pass --assets-dir <path> or set {ENV_ASSETS_DIR}."
    )


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def load_atlas_catalog(
    assets_dir: Optional[str] = None,
    *,
    verify_hashes: bool = False,
    available_only: bool = True,
) -> AtlasCatalog:
    """Load and validate ``maps.json`` from ``assets_dir``."""
    resolved = resolve_assets_dir(assets_dir)
    maps_path = os.path.join(resolved, "maps.json")
    with open(maps_path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    schema_ver = int(raw.get("SchemaVersion", 0))
    version = str(raw.get("Version", "")).strip()
    raw_maps = raw.get("Maps")
    if schema_ver not in (1, 2) or not version or not isinstance(raw_maps, list) or not raw_maps:
        raise ValueError("Invalid maps.json schema version or empty Maps list.")

    loaded_maps: List[AtlasMap] = []
    for item in raw_maps:
        teleports = tuple(
            AtlasTeleport(
                id=str(tp["Id"]).strip(),
                name=str(tp["Name"]).strip(),
                x=float(tp["X"]),
                y=float(tp["Y"]),
                arrival_map_id=str(tp["ArrivalMapId"]).strip(),
                arrival_radius=float(tp.get("ArrivalRadius", 35.0)),
                landing_x=float(tp["LandingX"]) if tp.get("LandingX") is not None else None,
                landing_y=float(tp["LandingY"]) if tp.get("LandingY") is not None else None,
                title_template=str(tp.get("TitleTemplate", "")),
                icon_template=str(tp.get("IconTemplate", "")),
                overlap_template=str(tp["OverlapTemplate"]) if tp.get("OverlapTemplate") else None,
            )
            for tp in (item.get("Teleports") or [])
        )
        amap = AtlasMap(
            id=str(item["Id"]).strip(),
            name=str(item["Name"]).strip(),
            floor=int(item.get("Floor", 0)),
            coordinate_version=str(item["CoordinateVersion"]).strip(),
            width=int(item["Width"]),
            height=int(item["Height"]),
            feature_file=str(item.get("FeatureFile", "")).strip(),
            feature_sha256=str(item.get("FeatureSha256", "")).strip(),
            local_map_scale=float(item["LocalMapScale"]),
            movement_scale=float(item["MovementScale"]),
            world_template=str(item.get("WorldTemplate", "")).strip(),
            teleports=teleports,
            landing_feature_file=str(item["LandingFeatureFile"]).strip() if item.get("LandingFeatureFile") else None,
            landing_feature_sha256=str(item["LandingFeatureSha256"]).strip() if item.get("LandingFeatureSha256") else None,
            terrain_detail_file=str(item["TerrainDetailFile"]).strip() if item.get("TerrainDetailFile") else None,
            terrain_detail_sha256=str(item["TerrainDetailSha256"]).strip() if item.get("TerrainDetailSha256") else None,
        )

        # Check index file presence (at least terrain detail OR feature index must exist when available_only=True)
        index_pairs: List[Tuple[str, str]] = []
        if amap.terrain_detail_file:
            index_pairs.append((amap.terrain_detail_file, amap.terrain_detail_sha256 or ""))
        if amap.feature_file:
            index_pairs.append((amap.feature_file, amap.feature_sha256))
        if amap.landing_feature_file:
            index_pairs.append((amap.landing_feature_file, amap.landing_feature_sha256 or ""))

        has_any = False
        for fname, expected_hash in index_pairs:
            fpath = os.path.join(resolved, fname)
            if os.path.isfile(fpath):
                has_any = True
                if verify_hashes and expected_hash:
                    actual = _sha256_file(fpath)
                    if actual != expected_hash.lower():
                        raise ValueError(f"SHA-256 mismatch for {fname}: expected {expected_hash}, got {actual}")
            elif not available_only:
                raise FileNotFoundError(f"Missing atlas index file: {fpath}")

        if not available_only or has_any:
            loaded_maps.append(amap)

    if not loaded_maps:
        raise ValueError(f"No usable map index files found in {resolved}.")

    return AtlasCatalog(
        schema_version=schema_ver,
        version=version,
        assets_dir=resolved,
        maps=tuple(loaded_maps),
    )


def validate_route(route: RouteDefinition, catalog: Optional[AtlasCatalog] = None) -> AtlasMap | None:
    """Validate route schema, point coordinates, facing angles, and teleport continuity."""
    if not (1 <= route.schema_version <= 4):
        raise ValueError(f"Unsupported route schemaVersion={route.schema_version} (expected 1..4).")
    if not route.name or len(route.name) > 80:
        raise ValueError("Route name must be 1..80 characters.")
    if not route.points or len(route.points) > 2000:
        raise ValueError("Route must contain 1..2000 points.")
    if route.schema_version == 1 and route.auto_pickup is None:
        raise ValueError("schemaVersion 1 routes must specify autoPickup.")
    if route.schema_version in (2, 3) and route.auto_pickup is not None:
        raise ValueError(f"schemaVersion {route.schema_version} routes must not specify autoPickup.")
    if route.schema_version >= 2 and (route.points[0].map is None or route.points[0].map != route.map):
        raise ValueError("First route point's map must match the route's starting map.")

    first_map: Optional[AtlasMap] = None
    expected_map: Optional[AtlasMap] = None
    if catalog is not None:
        first_map = catalog.resolve_ref(route.map)
        if first_map is None:
            raise ValueError(f"Unsupported start map: {route.map.to_dict()}")
        expected_map = first_map

    for idx, pt in enumerate(route.points):
        if not pt.name or len(pt.name) > 80:
            raise ValueError(f"Point #{idx} has invalid name.")
        if route.schema_version == 1 and (
            pt.map is not None or pt.facing_degrees is not None or pt.teleport_id is not None
        ):
            raise ValueError(f"Point #{idx} uses v2+ fields in a schemaVersion 1 route.")

        pt_ref = route.map if route.schema_version == 1 else pt.map
        if pt_ref is None:
            raise ValueError(f"Point #{idx} ({pt.name}) is missing map reference.")

        pt_map: Optional[AtlasMap] = None
        if catalog is not None:
            pt_map = catalog.resolve_ref(pt_ref)
            if pt_map is None:
                raise ValueError(f"Point #{idx} ({pt.name}) references unsupported map {pt_ref.to_dict()}.")

        if pt.teleport_id is not None:
            if pt_map is not None:
                node = pt_map.get_teleport(pt.teleport_id)
                if node is None:
                    raise ValueError(f"Point #{idx} ({pt.name}): teleportId '{pt.teleport_id}' not found in {pt_map.name}.")
                arrival_map = catalog.get_map(node.arrival_map_id) if catalog is not None else None
                if arrival_map is None and catalog is not None:
                    raise ValueError(f"Point #{idx} ({pt.name}): arrival map '{node.arrival_map_id}' missing.")
                expected_map = arrival_map
                if route.schema_version >= 3 and node.landing_x is not None and node.landing_y is not None and pt.landing is None:
                    raise ValueError(f"Point #{idx} ({pt.name}): teleport step missing landing coordinates.")
                if pt.landing is not None and arrival_map is not None:
                    if pt.landing.map.key() != arrival_map.key():
                        raise ValueError(f"Point #{idx} ({pt.name}): landing map mismatch.")
                    if not arrival_map.contains_xy(pt.landing.x, pt.landing.y):
                        raise ValueError(f"Point #{idx} ({pt.name}): landing coordinates out of bounds.")
        else:
            if pt.landing is not None:
                raise ValueError(f"Point #{idx} ({pt.name}): only teleport steps may include landing coordinates.")
            if expected_map is not None and pt_map is not None and pt_map.id != expected_map.id:
                raise ValueError(
                    f"Point #{idx} ({pt.name}) is on {pt_map.name}, but previous step ended on {expected_map.name}."
                )

        if route.schema_version >= 2 and not pt.is_teleport and pt.facing_degrees is None:
            raise ValueError(f"Point #{idx} ({pt.name}): missing facingDegrees.")
        if pt.facing_degrees is not None and (not math.isfinite(pt.facing_degrees) or not (0.0 <= pt.facing_degrees < 360.0)):
            raise ValueError(f"Point #{idx} ({pt.name}): invalid facingDegrees={pt.facing_degrees}.")

        if route.schema_version >= 3 and pt.is_teleport:
            if pt.x is not None or pt.y is not None:
                raise ValueError(f"Point #{idx} ({pt.name}): schemaVersion 3+ teleport must not set x/y.")
            continue

        if pt.x is None or pt.y is None or not (math.isfinite(pt.x) and math.isfinite(pt.y)):
            raise ValueError(f"Point #{idx} ({pt.name}): missing or non-finite x/y.")
        if pt_map is not None and not pt_map.contains_xy(pt.x, pt.y):
            raise ValueError(f"Point #{idx} ({pt.name}): ({pt.x}, {pt.y}) out of bounds for {pt_map.name}.")

    return first_map


def _read_route_json_bytes(path: str) -> Tuple[bytes, str]:
    """Read raw JSON bytes from a normal file path or a ``archive.zip::member.json`` virtual path."""
    if "::" in path:
        zip_path, member = path.split("::", 1)
        full_zip = os.path.abspath(zip_path)
        if not os.path.isfile(full_zip):
            raise FileNotFoundError(f"Route archive not found: {full_zip}")
        with zipfile.ZipFile(full_zip, "r") as zf:
            info = zf.getinfo(member)
            if info.file_size > 2 * 1024 * 1024:
                raise ValueError(f"Route archive entry exceeds 2MB limit: {path}")
            return zf.read(info), f"{full_zip}::{member}"

    full_path = os.path.abspath(path)
    if not os.path.isfile(full_path):
        raise FileNotFoundError(f"Route file not found: {full_path}")
    if os.path.getsize(full_path) > 2 * 1024 * 1024:
        raise ValueError(f"Route file exceeds 2MB limit: {full_path}")
    with open(full_path, "rb") as f:
        return f.read(), full_path


def load_route_file(
    path: str,
    catalog: Optional[AtlasCatalog] = None,
    *,
    validate: bool = True,
) -> RouteDefinition:
    """Parse an AzurAssistant route JSON file (or ``archive.zip::member.json``) and optionally validate."""
    raw_bytes, resolved_path = _read_route_json_bytes(path)
    raw = json.loads(raw_bytes.decode("utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("Route JSON root must be an object.")
    raw_points = raw.get("points")
    if not isinstance(raw_points, list):
        raise ValueError("Route JSON missing points list.")
    route = RouteDefinition(
        schema_version=int(raw.get("schemaVersion", 0)),
        name=str(raw.get("name", "")).strip(),
        map=RouteMapRef.from_dict(raw["map"]),
        points=tuple(RoutePoint.from_dict(p) for p in raw_points),
        auto_pickup=bool(raw["autoPickup"]) if raw.get("autoPickup") is not None else None,
        source_path=resolved_path,
    )
    if validate:
        validate_route(route, catalog)
    return route


def expand_route_paths(paths: Sequence[str]) -> List[str]:
    """Expand file, directory, or ``.zip`` archive arguments into a sorted list of route paths.

    Zip entries are represented as ``<abs_zip_path>::<member_name>``.
    """
    resolved: List[str] = []
    for raw in paths:
        if "::" in raw:
            zip_part, member = raw.split("::", 1)
            full_zip = os.path.abspath(zip_part)
            if not os.path.isfile(full_zip):
                raise FileNotFoundError(f"Route archive not found: {full_zip}")
            resolved.append(f"{full_zip}::{member}")
            continue
        full = os.path.abspath(raw)
        if os.path.isdir(full):
            for entry in sorted(os.listdir(full)):
                if entry.lower().endswith(".json"):
                    resolved.append(os.path.join(full, entry))
        elif os.path.isfile(full) and full.lower().endswith(".zip"):
            with zipfile.ZipFile(full, "r") as zf:
                members = sorted(
                    n for n in zf.namelist() if n.lower().endswith(".json") and not n.startswith("__MACOSX/")
                )
            if not members:
                raise ValueError(f"No .json route files found inside archive: {full}")
            for m in members:
                resolved.append(f"{full}::{m}")
        elif os.path.isfile(full):
            resolved.append(full)
        else:
            raise FileNotFoundError(f"Route path not found: {full}")
    return resolved


__all__ = [
    "AtlasCatalog",
    "AtlasMap",
    "AtlasTeleport",
    "DEFAULT_LOCAL_ASSETS_DIR",
    "ENV_ASSETS_DIR",
    "RouteDefinition",
    "RouteLanding",
    "RouteMapRef",
    "RoutePoint",
    "expand_route_paths",
    "load_atlas_catalog",
    "load_route_file",
    "resolve_assets_dir",
    "validate_route",
]
