"""Offline unit & CLI integration tests for AzurAssistant-compatible route support in azp."""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import zipfile
from unittest import mock

import cv2
import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from azp import route_atlas, route_runner, route_schema  # noqa: E402
from azp.cli import build_parser as build_win_parser  # noqa: E402
from azp_macos.cli import build_parser as build_mac_parser  # noqa: E402


def _make_synthetic_atlas_image(width: int = 2048, height: int = 2048, seed: int = 17) -> np.ndarray:
    """Create a richly textured synthetic map atlas suitable for both AZTD (DoG) and AZMF (SIFT)."""
    rng = np.random.default_rng(seed)
    base = np.full((height, width, 3), (48, 92, 54), dtype=np.uint8)
    im = Image.fromarray(base)
    dr = ImageDraw.Draw(im)

    # Distinct roads, lakes, cliffs, polygons across the whole atlas
    for _ in range(180):
        x0 = int(rng.integers(40, width - 40))
        y0 = int(rng.integers(40, height - 40))
        r = int(rng.integers(18, 85))
        col = tuple(int(c) for c in rng.integers(55, 195, size=3))
        shape = int(rng.integers(0, 3))
        if shape == 0:
            dr.ellipse([x0 - r, y0 - r, x0 + r, y0 + r], fill=col, outline=(28, 38, 30), width=3)
        elif shape == 1:
            dr.rectangle([x0 - r, y0 - r // 2, x0 + r, y0 + r // 2], fill=col, outline=(25, 35, 28), width=3)
        else:
            dr.polygon([(x0, y0 - r), (x0 + r, y0 + r // 2), (x0 - r, y0 + r // 3)], fill=col)

    for _ in range(40):
        pts = [(int(rng.integers(60, width - 60)), int(rng.integers(60, height - 60))) for _ in range(3)]
        dr.line(pts, fill=(168, 162, 110), width=int(rng.integers(8, 22)))

    return np.asarray(im, dtype=np.uint8)


def _write_aztd(path: str, atlas_rgb: np.ndarray, factor: int = 6) -> str:
    """Encode a synthetic atlas RGB image into an AZTD v1 binary index and return its SHA-256."""
    h, w = atlas_rgb.shape[:2]
    cols = round(w / factor)
    rows = round(h / factor)
    gray = cv2.cvtColor(atlas_rgb, cv2.COLOR_RGB2GRAY)
    small = cv2.resize(gray, (cols, rows), interpolation=cv2.INTER_AREA).astype(np.float32)
    dog = cv2.GaussianBlur(small, (0, 0), 0.65) - cv2.GaussianBlur(small, (0, 0), 2.4)
    quant = np.clip(np.round((dog + 32.0) * 4.0), 0, 255).astype(np.uint8)
    compressed = gzip.compress(quant.tobytes())
    with open(path, "wb") as f:
        f.write(b"AZTD")
        f.write(struct.pack("<iiii", 1, cols, rows, factor))
        f.write(compressed)
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _write_azmf(path: str, atlas_rgb: np.ndarray, ref_factor: float = 2.0) -> str:
    """Encode SIFT features of ``atlas_rgb`` into an AZMF v1 binary index and return its SHA-256."""
    h, w = atlas_rgb.shape[:2]
    gray = cv2.cvtColor(atlas_rgb, cv2.COLOR_RGB2GRAY)
    sw = max(64, int(round(w / ref_factor)))
    sh = max(64, int(round(h / ref_factor)))
    scaled = cv2.resize(gray, (sw, sh), interpolation=cv2.INTER_AREA)
    sift = cv2.SIFT_create(nfeatures=4000, nOctaveLayers=3, contrastThreshold=0.02)
    kps, desc = sift.detectAndCompute(scaled, None)
    assert kps and desc is not None and len(kps) >= 150, len(kps) if kps else 0
    pts = np.array([kp.pt for kp in kps], dtype=np.float32)
    desc32 = desc.astype(np.float32)
    with open(path, "wb") as f:
        f.write(b"AZMF")
        f.write(struct.pack("<iid", 1, len(kps), float(ref_factor)))
        f.write(pts.tobytes())
        f.write(desc32.tobytes())
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _build_temp_assets(tmpdir: str, atlas_rgb: np.ndarray) -> str:
    aztd_name = "test-terrain-detail.bin"
    azmf_name = "test-features.bin"
    aztd_hash = _write_aztd(os.path.join(tmpdir, aztd_name), atlas_rgb)
    azmf_hash = _write_azmf(os.path.join(tmpdir, azmf_name), atlas_rgb)
    maps_doc = {
        "SchemaVersion": 2,
        "Version": "test-1.0",
        "Maps": [
            {
                "Id": "100000",
                "Name": "新芽山谷",
                "Floor": 0,
                "CoordinateVersion": "map-pixel-v1",
                "Width": int(atlas_rgb.shape[1]),
                "Height": int(atlas_rgb.shape[0]),
                "FeatureFile": azmf_name,
                "FeatureSha256": azmf_hash,
                "LandingFeatureFile": azmf_name,
                "LandingFeatureSha256": azmf_hash,
                "TerrainDetailFile": aztd_name,
                "TerrainDetailSha256": aztd_hash,
                "LocalMapScale": 1.25,
                "MovementScale": 1.0,
                "WorldTemplate": "world-valley",
                "Teleports": [
                    {
                        "Id": "valley-wolf-plain",
                        "Name": "狼嚎平原·星脉节点",
                        "X": 920.0,
                        "Y": 860.0,
                        "TitleTemplate": "valley-wolf-plain-title",
                        "IconTemplate": "map-node-icon",
                        "ArrivalMapId": "100000",
                        "ArrivalRadius": 35.0,
                        "LandingX": 940.0,
                        "LandingY": 880.0,
                    }
                ],
            }
        ],
    }
    with open(os.path.join(tmpdir, "maps.json"), "w", encoding="utf-8") as f:
        json.dump(maps_doc, f, ensure_ascii=False, indent=2)
    return tmpdir


def _make_world_frame_from_atlas(
    atlas_rgb: np.ndarray,
    center_x: float,
    center_y: float,
    facing_deg: float = 90.0,
    size: tuple[int, int] = (1920, 1080),
) -> Image.Image:
    """Render a synthetic world HUD frame whose minimap samples ``atlas_rgb`` at exact scale 2.273."""
    scale = route_atlas.AZTD_SCALE
    # Sample 185x185 minimap pixels covering [-92..+92] * scale around (center_x, center_y)
    half_px = 92
    span = int(round(half_px * scale))
    x0, y0 = int(round(center_x)) - span, int(round(center_y)) - span
    x1, y1 = x0 + 2 * span + 1, y0 + 2 * span + 1
    patch = atlas_rgb[y0:y1, x0:x1]
    mm = cv2.resize(patch, (185, 185), interpolation=cv2.INTER_AREA)

    frame = np.full((1080, 1920, 3), (32, 44, 38), dtype=np.uint8)
    cx, cy = route_atlas.ATLAS_MINIMAP_CX, route_atlas.ATLAS_MINIMAP_CY
    frame[cy - 92 : cy + 93, cx - 92 : cx + 93] = mm
    # Overlay bright white POI and vivid blue quest icon to verify masking
    frame[cy - 45 : cy - 33, cx + 32 : cx + 44] = (248, 248, 248)
    frame[cy + 26 : cy + 40, cx - 48 : cx - 34] = (30, 132, 248)

    im = Image.fromarray(frame)
    dr = ImageDraw.Draw(im)
    # Draw golden player chevron at minimap center
    rad = math.radians(facing_deg)
    verts = []
    for vx, vy in ((0.0, -8.5), (6.5, 7.5), (0.0, 3.8), (-6.5, 7.5)):
        rx = vx * math.cos(rad) - vy * math.sin(rad)
        ry = vx * math.sin(rad) + vy * math.cos(rad)
        verts.append((cx + rx, cy + ry))
    dr.polygon(verts, fill=(245, 205, 70))

    if size != (1920, 1080):
        im = im.resize(size, Image.Resampling.BILINEAR)
    return im


def _make_local_map_frame_from_atlas(
    atlas_rgb: np.ndarray,
    view_center_xy: tuple[float, float],
    scale: float = 1.25,
    player_atlas_xy: tuple[float, float] | None = None,
    player_facing_deg: float = 45.0,
    canvas_size: tuple[int, int] = (1920, 1080),
) -> Image.Image:
    """Render a synthetic open region map frame (supporting both 16:9 and non-16:9 aspect ratios)."""
    w, h = canvas_size
    aspect = w / float(h)
    ui_scale = (h / 1080.0) if aspect >= (1920.0 / 1080.0) else (w / 1920.0)
    iso_w = int(round(w / ui_scale))
    iso_h = int(round(h / ui_scale))

    # Map isotropic screen pixel (sx, sy) -> atlas (view_cx + (sx - iso_w/2)*scale, view_cy + (sy - iso_h/2)*scale)
    vcx, vcy = view_center_xy
    mat = np.array(
        [
            [scale, 0.0, vcx - (iso_w * 0.5) * scale],
            [0.0, scale, vcy - (iso_h * 0.5) * scale],
        ],
        dtype=np.float64,
    )
    iso = cv2.warpAffine(atlas_rgb, mat, (iso_w, iso_h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
    im = Image.fromarray(iso)

    if player_atlas_xy is not None:
        psx = iso_w * 0.5 + (player_atlas_xy[0] - vcx) / scale
        psy = iso_h * 0.5 + (player_atlas_xy[1] - vcy) / scale
        dr = ImageDraw.Draw(im)
        rad = math.radians(player_facing_deg)
        outer = []
        inner = []
        for vx, vy in ((0.0, -13.0), (10.0, 11.0), (0.0, 5.5), (-10.0, 11.0)):
            rx = vx * math.cos(rad) - vy * math.sin(rad)
            ry = vx * math.sin(rad) + vy * math.cos(rad)
            outer.append((psx + rx, psy + ry))
            inner.append((psx + rx * 0.68, psy + ry * 0.68))
        dr.polygon(outer, fill=(175, 115, 65))   # opaque brown outline
        dr.polygon(inner, fill=(246, 198, 72))   # golden interior

    if (iso_w, iso_h) != (w, h):
        im = im.resize((w, h), Image.Resampling.BILINEAR)
    return im


def _test_schema_and_validation(assets_dir: str) -> None:
    catalog = route_schema.load_atlas_catalog(assets_dir, verify_hashes=True, available_only=False)
    assert len(catalog.maps) == 1 and catalog.maps[0].id == "100000"

    valid_v4 = {
        "schemaVersion": 4,
        "name": "测试采矿路线",
        "map": {"id": "100000", "floor": 0, "coordinateVersion": "map-pixel-v1"},
        "autoPickup": True,
        "points": [
            {
                "name": "狼嚎平原·星脉节点",
                "map": {"id": "100000", "floor": 0, "coordinateVersion": "map-pixel-v1"},
                "teleportId": "valley-wolf-plain",
                "landing": {
                    "map": {"id": "100000", "floor": 0, "coordinateVersion": "map-pixel-v1"},
                    "x": 940.0,
                    "y": 880.0,
                },
            },
            {
                "name": "尘石",
                "x": 960.5,
                "y": 905.2,
                "map": {"id": "100000", "floor": 0, "coordinateVersion": "map-pixel-v1"},
                "facingDegrees": 135.0,
            },
        ],
    }
    with tempfile.TemporaryDirectory() as tmp:
        rpath = os.path.join(tmp, "route_ok.json")
        with open(rpath, "w", encoding="utf-8") as f:
            json.dump(valid_v4, f, ensure_ascii=False)
        parsed = route_schema.load_route_file(rpath, catalog, validate=True)
        summary = parsed.to_summary()
        assert summary["teleports"] == 1 and summary["waypoints"] == 1 and summary["auto_pickup"] is True

        # Missing landing coordinates in v4 teleport must fail validation
        bad = json.loads(json.dumps(valid_v4))
        del bad["points"][0]["landing"]
        bad_path = os.path.join(tmp, "route_bad.json")
        with open(bad_path, "w", encoding="utf-8") as f:
            json.dump(bad, f, ensure_ascii=False)
        try:
            route_schema.load_route_file(bad_path, catalog, validate=True)
            raise AssertionError("Expected ValueError for missing teleport landing")
        except ValueError:
            pass

        expanded = route_schema.expand_route_paths([tmp])
        assert len(expanded) == 2

        # .zip route archive direct expansion & loading
        zpath = os.path.join(tmp, "egg_pack.zip")
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("routes/egg_all.json", json.dumps(valid_v4, ensure_ascii=False))
            zf.writestr("routes/readme.txt", "notes")
        z_expanded = route_schema.expand_route_paths([zpath])
        assert len(z_expanded) == 1 and z_expanded[0].endswith("::routes/egg_all.json"), z_expanded
        z_route = route_schema.load_route_file(z_expanded[0], catalog, validate=True)
        assert z_route.name == "测试采矿路线" and len(z_route.points) == 2


def _test_atlas_aztd_and_azmf(assets_dir: str, atlas_rgb: np.ndarray) -> None:
    catalog = route_schema.load_atlas_catalog(assets_dir, verify_hashes=True)
    locator = route_atlas.RouteAtlasLocator(catalog)

    # 1. AZTD minimap localization at 1080p and 720p (with white+blue icons & golden heading chevron)
    target_xy = (1120.0, 960.0)
    f1080 = _make_world_frame_from_atlas(atlas_rgb, target_xy[0], target_xy[1], facing_deg=90.0, size=(1920, 1080))
    loc1080 = locator.locate_minimap(f1080)
    assert loc1080["ok"] is True and loc1080["method"] == "aztd", loc1080
    assert abs(float(loc1080["x"]) - target_xy[0]) <= 6.0 and abs(float(loc1080["y"]) - target_xy[1]) <= 6.0, loc1080
    assert loc1080["facing_deg"] is not None and abs(route_runner.shortest_angle_delta(90.0, float(loc1080["facing_deg"]))) <= 6.0

    f720 = _make_world_frame_from_atlas(atlas_rgb, target_xy[0], target_xy[1], facing_deg=225.0, size=(1280, 720))
    loc720 = locator.locate_minimap(f720)
    assert loc720["ok"] is True and loc720["method"] == "aztd", loc720
    assert abs(float(loc720["x"]) - target_xy[0]) <= 8.0 and abs(float(loc720["y"]) - target_xy[1]) <= 8.0, loc720
    assert loc720["facing_deg"] is not None and abs(route_runner.shortest_angle_delta(225.0, float(loc720["facing_deg"]))) <= 8.0

    # 2. Blank frame must cleanly fail without exploding NCC
    blank = Image.new("RGB", (1920, 1080), (45, 85, 50))
    loc_blank = locator.locate_minimap(blank)
    assert loc_blank["ok"] is False, loc_blank

    # 3. AZMF local map registration + player arrow detection at BOTH 1920x1080 and non-16:9 macOS 1920x886
    for canvas_sz in ((1920, 1080), (1920, 886)):
        mframe = _make_local_map_frame_from_atlas(
            atlas_rgb,
            view_center_xy=(1024.0, 1024.0),
            scale=1.25,
            player_atlas_xy=(1100.0, 950.0),
            player_facing_deg=45.0,
            canvas_size=canvas_sz,
        )
        mres = locator.locate_local_map(mframe, detect_player=True)
        assert mres["ok"] is True and mres["map_id"] == "100000", (canvas_sz, mres)
        assert mres["x"] is not None and mres["y"] is not None, (canvas_sz, mres)
        assert abs(float(mres["x"]) - 1100.0) <= 12.0 and abs(float(mres["y"]) - 950.0) <= 12.0, (canvas_sz, mres)
        assert mres["facing_deg"] is not None and abs(route_runner.shortest_angle_delta(45.0, float(mres["facing_deg"]))) <= 12.0


def _test_runner_logic_and_mocks(assets_dir: str) -> None:
    # 1. plan_map_drag geometry
    tf = route_atlas.SimilarityTransform(1.25, 0.0, 0.0, 0.0, inliers=80, matches=100, median_error=0.5, coverage=0.8)
    # In-bounds screen point (960, 540) -> atlas (1200, 675) -> no drag needed
    assert route_runner.plan_map_drag(tf, 1200.0, 675.0) is None
    # Far right off-screen atlas point -> drag left (to_x < from_x)
    gesture = route_runner.plan_map_drag(tf, 3000.0, 675.0)
    assert gesture is not None and gesture[1][0] < gesture[0][0], gesture

    # 2. Mocked move_to_coordinate + collect_at_waypoint + teleport_to_node + run_route
    catalog = route_schema.load_atlas_catalog(assets_dir)
    locator = route_atlas.RouteAtlasLocator(catalog)
    fake_world = Image.new("RGB", (1920, 1080), (40, 80, 45))
    sim_fixes = iter(
        [
            {"ok": True, "map_id": "100000", "x": 940.0, "y": 880.0, "facing_deg": 0.0},
            {"ok": True, "map_id": "100000", "x": 940.0, "y": 880.0, "facing_deg": 90.0},
            {"ok": True, "map_id": "100000", "x": 965.0, "y": 880.0, "facing_deg": 90.0},
            {"ok": True, "map_id": "100000", "x": 999.0, "y": 880.0, "facing_deg": 90.0},
        ]
    )
    walk_calls: list[float] = []
    turn_calls: list[int] = []

    def fake_locate(*args, **kwargs):
        return next(sim_fixes, {"ok": True, "map_id": "100000", "x": 1000.0, "y": 880.0, "facing_deg": 90.0})

    def fake_walk(direction="w", duration=1.0, **kwargs):
        walk_calls.append(duration)
        return True

    def fake_turn(dx, dy=0, **kwargs):
        turn_calls.append(dx)

    with (
        mock.patch.object(route_runner, "focus_game", return_value=object()),
        mock.patch.object(route_runner, "capture_client", return_value=fake_world),
        mock.patch.object(route_runner.vision, "check_hud_state", return_value={"in_world_hud": True}),
        mock.patch.object(route_runner.actions, "walk", side_effect=fake_walk),
        mock.patch.object(route_runner.actions, "turn_camera", side_effect=fake_turn),
        mock.patch.object(route_runner.ctl, "hold_keys"),
        mock.patch.object(route_runner.ctl, "release_movement_keys"),
        mock.patch.object(route_runner.time, "sleep"),
        mock.patch.object(locator, "locate_minimap", side_effect=fake_locate),
    ):
        mv = route_runner.move_to_coordinate(locator, "100000", 1000.0, 880.0, arrive_px=5.0)
        assert mv["ok"] is True and mv["arrived"] is True, mv
        assert len(turn_calls) >= 1 and len(walk_calls) >= 1

    # 3. collect_at_waypoint: harvests gatherable item, skips NPC, respects allowlist
    f_taps: list[str] = []
    prompts = iter(
        [
            {"has_interact_f": True, "primary": "尘石", "category": "gather"},
            {"has_interact_f": True, "primary": "商店", "category": "npc"},
        ]
    )
    with (
        mock.patch.object(route_runner, "focus_game", return_value=object()),
        mock.patch.object(route_runner, "capture_client", return_value=fake_world),
        mock.patch.object(route_runner.vision, "is_reward_popup", return_value=False),
        mock.patch.object(route_runner.vision, "detect_interact_prompt", return_value=(False, 0.0)),
        mock.patch.object(route_runner.ocr_tpl, "read_interact_prompt", side_effect=lambda _: next(prompts, {"has_interact_f": False})),
        mock.patch.object(route_runner.ctl, "tap", side_effect=lambda k, **kw: f_taps.append(k)),
        mock.patch.object(route_runner.ctl, "release_movement_keys"),
        mock.patch.object(route_runner.time, "sleep"),
    ):
        col = route_runner.collect_at_waypoint(point_name="尘石", max_actions=5)
        assert col["ok"] is True and col["count"] == 1 and f_taps == ["f"], (col, f_taps)
        assert any("商店:npc" in s for s in col["skipped"]), col

    # 3b. Mystery egg pickup triggers showcase wait & click dismissal
    egg_clicks: list[tuple[float, float]] = []
    egg_prompts = iter([{"has_interact_f": True, "primary": "神秘的蛋", "category": "collectible"}])
    popup_seq = iter([False, False, True, False, False])
    hud_seq = iter([{"in_world_hud": True}, {"in_world_hud": False}, {"in_world_hud": True}, {"in_world_hud": True}])
    with (
        mock.patch.object(route_runner, "focus_game", return_value=object()),
        mock.patch.object(route_runner, "capture_client", return_value=fake_world),
        mock.patch.object(route_runner.vision, "is_reward_popup", side_effect=lambda _: next(popup_seq, False)),
        mock.patch.object(route_runner.vision, "check_hud_state", side_effect=lambda _: next(hud_seq, {"in_world_hud": True})),
        mock.patch.object(route_runner.ocr_tpl, "read_interact_prompt", side_effect=lambda _: next(egg_prompts, {"has_interact_f": False, "ratio": 0.0})),
        mock.patch.object(route_runner.ctl, "tap"),
        mock.patch.object(route_runner.ctl, "mouse_click_client", side_effect=lambda x, y, **kw: egg_clicks.append((x, y))),
        mock.patch.object(route_runner.ctl, "release_movement_keys"),
        mock.patch.object(route_runner.time, "sleep"),
    ):
        col_egg = route_runner.collect_at_waypoint(point_name="蛋1", max_actions=4)
        assert col_egg["ok"] is True and col_egg["count"] == 1, col_egg
        assert col_egg["collected"][0]["egg"] is True and col_egg["collected"][0]["showcase_dismissed"] is True, col_egg
        assert len(egg_clicks) == 1, egg_clicks

    # 3c. Close-range stuck step triggers double-jump recovery instead of looping forever
    dj_calls: list[str] = []
    stuck_fixes = iter(
        [
            {"ok": True, "map_id": "100000", "x": 990.0, "y": 880.0, "facing_deg": 90.0},
            {"ok": True, "map_id": "100000", "x": 990.2, "y": 880.0, "facing_deg": 90.0},  # stalled at dist=10px
            {"ok": True, "map_id": "100000", "x": 999.0, "y": 880.0, "facing_deg": 90.0},  # cleared after double-jump
        ]
    )
    with (
        mock.patch.object(route_runner, "focus_game", return_value=object()),
        mock.patch.object(route_runner, "capture_client", return_value=fake_world),
        mock.patch.object(route_runner.vision, "check_hud_state", return_value={"in_world_hud": True}),
        mock.patch.object(route_runner.actions, "walk", return_value=True),
        mock.patch.object(route_runner, "_double_jump_move", side_effect=lambda d="w", **kw: (dj_calls.append(d), True)[1]),
        mock.patch.object(route_runner.ctl, "release_movement_keys"),
        mock.patch.object(route_runner.time, "sleep"),
        mock.patch.object(locator, "locate_minimap", side_effect=lambda *a, **k: next(stuck_fixes)),
    ):
        mv_dj = route_runner.move_to_coordinate(locator, "100000", 1000.0, 880.0, arrive_px=4.5)
        assert mv_dj["ok"] is True and mv_dj["arrived"] is True and dj_calls == ["w"], (mv_dj, dj_calls)

    # 4. dry_run via run_route & CLI subcommand integration
    route_doc = {
        "schemaVersion": 4,
        "name": "CLI测试路线",
        "map": {"id": "100000", "floor": 0, "coordinateVersion": "map-pixel-v1"},
        "autoPickup": True,
        "points": [
            {
                "name": "狼嚎平原·星脉节点",
                "map": {"id": "100000", "floor": 0, "coordinateVersion": "map-pixel-v1"},
                "teleportId": "valley-wolf-plain",
                "landing": {
                    "map": {"id": "100000", "floor": 0, "coordinateVersion": "map-pixel-v1"},
                    "x": 940.0,
                    "y": 880.0,
                },
            },
            {
                "name": "尘石",
                "x": 980.0,
                "y": 890.0,
                "map": {"id": "100000", "floor": 0, "coordinateVersion": "map-pixel-v1"},
                "facingDegrees": 95.0,
            },
        ],
    }
    with tempfile.TemporaryDirectory() as tmp:
        rpath = os.path.join(tmp, "cli_route.json")
        with open(rpath, "w", encoding="utf-8") as f:
            json.dump(route_doc, f, ensure_ascii=False)

        dry = route_runner.run_route(rpath, assets_dir=assets_dir, dry_run=True)
        assert dry["ok"] is True and dry["dry_run"] is True and len(dry["points"]) == 2, dry

        # CLI subprocess checks: route-validate + route-run --dry-run
        r_val = subprocess.run(
            [sys.executable, os.path.join(ROOT, "azp.py"), "route-validate", rpath, "--assets-dir", assets_dir, "--verify-hashes"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert r_val.returncode == 0, (r_val.stdout, r_val.stderr)
        j_val = json.loads(r_val.stdout)
        assert j_val["ok"] is True and j_val["validated"] == 1, j_val

        r_run = subprocess.run(
            [sys.executable, os.path.join(ROOT, "azp.py"), "route-run", rpath, "--assets-dir", assets_dir, "--dry-run"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert r_run.returncode == 0, (r_run.stdout, r_run.stderr)
        j_run = json.loads(r_run.stdout)
        assert j_run["ok"] is True and j_run["dry_run"] is True, j_run

    # Verify both Windows and macOS parsers expose route commands
    wp = build_win_parser()
    for argv in (
        ["route-validate", "a.json"],
        ["route-locate", "--local-map"],
        ["route-run", "a.json", "--dry-run", "--pickup"],
    ):
        assert callable(wp.parse_args(argv).func), argv

    mp = build_mac_parser()
    for argv in (["route-validate", "a.json"], ["route-locate", "--frame", "x.png"]):
        assert callable(mp.parse_args(argv).func), argv


def _test_bootstrap_and_hud_recovery(assets_dir: str) -> None:
    catalog = route_schema.load_atlas_catalog(assets_dir)
    locator = route_atlas.RouteAtlasLocator(catalog)
    fake_world = Image.new("RGB", (1920, 1080), (40, 80, 45))

    # 1. Transient 1-frame HUD flicker must recover instead of aborting with not_in_world_hud
    hud_seq = iter([{"in_world_hud": False, "loading": False}, {"in_world_hud": True, "loading": False}])
    with (
        mock.patch.object(route_runner, "focus_game", return_value=object()),
        mock.patch.object(route_runner, "capture_client", return_value=fake_world),
        mock.patch.object(route_runner.vision, "check_hud_state", side_effect=lambda _f: next(hud_seq, {"in_world_hud": True})),
        mock.patch.object(route_runner.vision, "is_reward_popup", return_value=False),
        mock.patch.object(route_runner.time, "sleep", return_value=None),
        mock.patch.object(locator, "locate_minimap", return_value={"ok": True, "map_id": "100000", "x": 965.0, "y": 880.0, "facing_deg": 90.0}),
        mock.patch.object(route_runner.ctl, "release_movement_keys"),
    ):
        mv = route_runner.move_to_coordinate(locator, "100000", 965.0, 880.0, arrive_px=5.0)
        assert mv["ok"] is True and mv["arrived"] is True, mv

    # 2. Persistent non-HUD (e.g. revive screen) invokes ocr_tpl.recover_anomaly and resumes cleanly
    hud_calls = {"n": 0}
    def _hud_after_revive(_f):
        hud_calls["n"] += 1
        return {"in_world_hud": hud_calls["n"] >= 6, "loading": False}

    with (
        mock.patch.object(route_runner, "focus_game", return_value=object()),
        mock.patch.object(route_runner, "capture_client", return_value=fake_world),
        mock.patch.object(route_runner.vision, "check_hud_state", side_effect=_hud_after_revive),
        mock.patch.object(route_runner.vision, "is_reward_popup", return_value=False),
        mock.patch.object(route_runner.time, "sleep", return_value=None),
        mock.patch.object(route_runner.ocr_tpl, "recover_anomaly", return_value={"ok": True, "executed": "clicked_revive"}) as m_rec,
        mock.patch.object(route_runner.world_ops, "wait_for_hud", return_value={"ok": True}) as m_wait,
        mock.patch.object(locator, "locate_minimap", return_value={"ok": True, "map_id": "100000", "x": 965.0, "y": 880.0, "facing_deg": 90.0}),
        mock.patch.object(route_runner.ctl, "release_movement_keys"),
    ):
        mv2 = route_runner.move_to_coordinate(locator, "100000", 965.0, 880.0, arrive_px=5.0)
        assert mv2["ok"] is True and m_rec.called and m_wait.called, mv2

    # 3. _bootstrap_route_start teleports to nearest same-map Star Vein when starting far from point 0
    with (
        mock.patch.object(route_runner, "focus_game", return_value=object()),
        mock.patch.object(route_runner, "capture_client", return_value=fake_world),
        mock.patch.object(locator, "locate_minimap", return_value={"ok": True, "map_id": "100000", "x": 100.0, "y": 100.0}),
        mock.patch.object(route_runner, "teleport_to_node", return_value={"ok": True, "landing": {"ok": True, "map_id": "100000", "x": 940.0, "y": 880.0}}) as m_tp,
    ):
        boot = route_runner._bootstrap_route_start(locator, "100000", 960.0, 900.0)
        assert boot is not None and boot["ok"] is True and boot["action"] == "bootstrap_nearest_teleport" and m_tp.called, boot


def run_tests() -> None:
    atlas_rgb = _make_synthetic_atlas_image(2048, 2048, seed=17)
    with tempfile.TemporaryDirectory() as assets_dir:
        _build_temp_assets(assets_dir, atlas_rgb)
        _test_schema_and_validation(assets_dir)
        _test_atlas_aztd_and_azmf(assets_dir, atlas_rgb)
        _test_runner_logic_and_mocks(assets_dir)
        _test_bootstrap_and_hud_recovery(assets_dir)
    print("ALL_ROUTE_TESTS_PASSED")


if __name__ == "__main__":
    run_tests()
