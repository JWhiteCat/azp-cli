"""Offline unit & CLI integration tests for upgraded azp/navmesh.py (EDT clearance, NoGoZone, push_through, corridor nav)."""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from azp import navmesh  # noqa: E402


def _make_blank_costmap(
    name: str = "syn_grid",
    width: int = 1920,
    height: int = 1080,
    cell_size: int = 10,
    default_cost: float = 2.1,
) -> navmesh.CostMap25D:
    """Create a clean flat-grass CostMap25D directly at grid resolution for exact geometric tests."""
    gh = height // cell_size
    gw = width // cell_size
    base = np.full((gh, gw), default_cost, dtype=np.float32)
    tclass = np.full((gh, gw), navmesh.TERRAIN_GRASS, dtype=np.uint8)
    slope = np.zeros((gh, gw), dtype=np.float32)
    small_rgb = np.full((height // 2, width // 2, 3), (42, 86, 42), dtype=np.uint8)
    return navmesh.CostMap25D(
        name=name,
        width=width,
        height=height,
        cell_size=cell_size,
        base_cost=base,
        terrain_class=tclass,
        slope_map=slope,
        map_rgb_small=small_rgb,
    )


def _fill_rect_terrain(
    cmap: navmesh.CostMap25D,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    terrain: int,
    cost: float,
) -> None:
    cs = cmap.cell_size
    cx1, cy1 = max(0, x1 // cs), max(0, y1 // cs)
    cx2, cy2 = min(cmap.gw, (x2 + cs - 1) // cs), min(cmap.gh, (y2 + cs - 1) // cs)
    cmap.terrain_class[cy1:cy2, cx1:cx2] = terrain
    cmap.base_cost[cy1:cy2, cx1:cx2] = cost


def _sample_segment_cells(
    cmap: navmesh.CostMap25D,
    p0: tuple[float, float],
    p1: tuple[float, float],
    step_px: float = 3.0,
) -> list[tuple[float, float]]:
    dist = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
    steps = max(2, int(math.ceil(dist / step_px)))
    return [
        (p0[0] + (p1[0] - p0[0]) * t / steps, p0[1] + (p1[1] - p0[1]) * t / steps)
        for t in range(steps + 1)
    ]


def _test_edt_clearance_and_corridor_routing() -> None:
    # Build a synthetic map with two east-west corridors between x=500..1100:
    # - Northern narrow corridor: y=470..490 (2 cells = 20px wide, shorter from start/goal at y=480)
    # - Southern wide corridor: y=570..710 (14 cells = 140px wide, slight detour south)
    # Everything else between x=500..1100 (y<470, 490..570, y>710) is water.
    cmap = _make_blank_costmap(name="corridor_test", cell_size=10)
    _fill_rect_terrain(cmap, 500, 0, 1100, 470, navmesh.TERRAIN_WATER, 32.0)
    _fill_rect_terrain(cmap, 500, 490, 1100, 570, navmesh.TERRAIN_WATER, 32.0)
    _fill_rect_terrain(cmap, 500, 710, 1100, 1080, navmesh.TERRAIN_WATER, 32.0)

    clr_g, blk_g = cmap.compute_clearance_field(mode="ground")
    assert clr_g.shape == (cmap.gh, cmap.gw) and clr_g.dtype == np.float32
    assert blk_g.shape == (cmap.gh, cmap.gw) and blk_g.dtype == np.bool_
    assert float(clr_g.max()) <= 72.0 + 1e-4
    # Inside water -> blocked & clearance 0
    wx, wy = cmap.px_to_cell(800, 530)
    assert bool(blk_g[wy, wx]) is True and float(clr_g[wy, wx]) == 0.0
    # Center of narrow corridor (y=480) has small clearance (~10px) vs wide corridor center (y=640, ~70px)
    nx, ny = cmap.px_to_cell(800, 480)
    bx, by = cmap.px_to_cell(800, 640)
    assert float(clr_g[ny, nx]) <= 15.0, clr_g[ny, nx]
    assert float(clr_g[by, bx]) >= 60.0, clr_g[by, bx]

    # In fly mode, water is NOT blocked so clearance across water is high (capped at 72.0)
    clr_f, blk_f = cmap.compute_clearance_field(mode="fly")
    assert bool(blk_f[wy, wx]) is False and float(clr_f[wy, wx]) == 72.0

    # With clearance_weight=0.0, straight narrow corridor at y=480 is shorter and cheaper
    p_no_clr = cmap.find_path((420, 480), (1180, 480), mode="ground", clearance_weight=0.0)
    assert p_no_clr["ok"] is True, p_no_clr
    mid_ys_no_clr = [wp[1] for wp in p_no_clr["waypoints"] if 520 <= wp[0] <= 1080]
    assert mid_ys_no_clr and max(mid_ys_no_clr) <= 505.0, p_no_clr["waypoints"]

    # With clearance_weight=1.0, PriceField prefers the wide southern corridor (y~640)
    p_with_clr = cmap.find_path((420, 480), (1180, 480), mode="ground", clearance_weight=1.0)
    assert p_with_clr["ok"] is True, p_with_clr
    mid_ys_clr = [wp[1] for wp in p_with_clr["waypoints"] if 520 <= wp[0] <= 1080]
    assert mid_ys_clr and max(mid_ys_clr) >= 590.0, p_with_clr["waypoints"]
    assert float(p_with_clr["min_clearance_px"]) > float(p_no_clr["min_clearance_px"]), (
        p_with_clr["min_clearance_px"],
        p_no_clr["min_clearance_px"],
    )

    # Single-corridor wall avoidance: obstacle wall on top edge (y=400..460) near straight path y=475
    cmap2 = _make_blank_costmap(name="wall_hug_test", cell_size=10)
    _fill_rect_terrain(cmap2, 500, 380, 1100, 460, navmesh.TERRAIN_RUINS, 10.5)
    p_hug = cmap2.find_path((420, 475), (1180, 475), mode="ground", smooth=False, clearance_weight=0.0)
    p_away = cmap2.find_path((420, 475), (1180, 475), mode="ground", smooth=False, clearance_weight=1.5)
    assert p_hug["ok"] and p_away["ok"]
    avg_y_hug = float(np.mean([wp[1] for wp in p_hug["waypoints"] if 550 <= wp[0] <= 1050]))
    avg_y_away = float(np.mean([wp[1] for wp in p_away["waypoints"] if 550 <= wp[0] <= 1050]))
    assert avg_y_away > avg_y_hug + 15.0, (avg_y_hug, avg_y_away)

    # Verify soft obstacle (penalty < 15) and push_through obstacle are excluded from clearance blocked_mask
    cmap2.memory.record_obstacle(800, 700, radius=30.0, penalty=10.0, reason="soft")
    obs_hard = cmap2.memory.record_obstacle(950, 700, radius=30.0, penalty=25.0, reason="hard")
    _, blk_before = cmap2.compute_clearance_field(mode="ground")
    sx, sy = cmap2.px_to_cell(800, 700)
    hx, hy = cmap2.px_to_cell(950, 700)
    assert bool(blk_before[sy, sx]) is False
    assert bool(blk_before[hy, hx]) is True
    obs_hard.push_through = True
    _, blk_after = cmap2.compute_clearance_field(mode="ground", ignore_push_through=True)
    assert bool(blk_after[hy, hx]) is False


def _test_string_pulling_and_commit_dist() -> None:
    # Sharp L-bend around a static nogo pillar + ruins corner so naive chord would clip the corner
    cmap = _make_blank_costmap(name="corner_clip_test", cell_size=10)
    # Large nogo block in the lower-right quadrant (x=700..1100, y=420..820)
    cmap.memory.add_nogo(
        [(700, 420), (1100, 420), (1100, 820), (700, 820)],
        zone_id="corner_nogo",
        mode="ground",
    )
    # Additional ruins rim north of the corner to create a tight corridor at x=620..700
    _fill_rect_terrain(cmap, 520, 420, 620, 820, navmesh.TERRAIN_RUINS, 10.5)

    plan = cmap.find_path((660, 760), (1040, 350), mode="ground", smooth=True, clearance_weight=1.0)
    assert plan["ok"] is True, plan
    wps = plan["waypoints"]
    clrs = plan["clearance_px"]
    assert isinstance(wps, list) and isinstance(clrs, list)
    assert len(clrs) == len(wps), (len(clrs), len(wps))
    assert plan["min_clearance_px"] == round(min(clrs), 1), (plan["min_clearance_px"], clrs)

    # Sample along every smoothed segment and confirm zero clipping into the nogo polygon or ruins
    nogo_mask = cmap._rasterize_nogo_mask(mode="ground")
    for seg in plan["segments"]:
        for sx, sy in _sample_segment_cells(cmap, tuple(seg["from"]), tuple(seg["to"]), step_px=2.5):
            assert cmap.point_in_nogo(sx, sy, mode="ground") is None, (sx, sy, seg)
            cx, cy = cmap.px_to_cell(sx, sy)
            assert not bool(nogo_mask[cy, cx]), (sx, sy, seg)
            assert cmap.terrain_class[cy, cx] != navmesh.TERRAIN_RUINS, (sx, sy, seg)

    # Verify MaaEnd commit_dist_px formula directly on sharp turns (90 deg and 135 deg)
    # Waypoints: (100, 500) -> (200, 500) [E] -> (200, 400) [N, 90 deg] -> (130, 470) [SW, 135 deg]
    sharp_wps = [[100.0, 500.0], [200.0, 500.0], [200.0, 400.0], [130.0, 470.0]]
    sharp_clrs = [14.0, 12.0, 10.0, 22.0]
    segs = cmap.waypoints_to_segments(sharp_wps, ["move", "move", "move"], min_leg_px=24.0, waypoint_clearances=sharp_clrs)
    assert len(segs) == 3, segs

    # Segment 0: corridor_clearance = min(14, 12) = 12.0, turn = 90 deg
    s0 = segs[0]
    assert abs(float(s0["corridor_clearance_px"]) - 12.0) < 1e-6, s0
    assert abs(float(s0["turn_deg"]) - 90.0) < 0.2, s0
    max_commit_0 = 12.0 / math.sin(math.radians(90.0 / 2.0))
    assert float(s0["commit_dist_px"]) <= max_commit_0 + 1e-6, (s0["commit_dist_px"], max_commit_0)
    assert float(s0["commit_dist_px"]) <= 28.0
    assert s0["narrow_corridor"] is True
    assert 12.0 <= float(s0["arrive_radius_px"]) <= 28.0

    # Segment 1: corridor_clearance = min(12, 10) = 10.0, turn = 135 deg
    s1 = segs[1]
    assert abs(float(s1["corridor_clearance_px"]) - 10.0) < 1e-6, s1
    assert abs(float(s1["turn_deg"]) - 135.0) < 0.2, s1
    max_commit_1 = 10.0 / math.sin(math.radians(135.0 / 2.0))
    assert float(s1["commit_dist_px"]) <= max_commit_1 + 1e-6, (s1["commit_dist_px"], max_commit_1)
    assert float(s1["commit_dist_px"]) < float(s0["commit_dist_px"]), (s1, s0)
    assert s1["narrow_corridor"] is True
    assert abs(float(s1["arrive_radius_px"]) - 12.0) < 1e-6, s1  # clamped up to min 12.0

    # Final segment: turn_deg = 0.0 -> commit_dist_px = base_commit (28.0)
    s2 = segs[2]
    assert float(s2["turn_deg"]) == 0.0 and float(s2["commit_dist_px"]) == 28.0, s2

    # Backward compatibility: calling waypoints_to_segments without waypoint_clearances
    segs_compat = cmap.waypoints_to_segments(sharp_wps, ["move", "move", "move"])
    assert len(segs_compat) == 3
    assert all(float(s["corridor_clearance_px"]) == 18.0 and s["narrow_corridor"] is False for s in segs_compat)


def _test_nogo_zones_and_persistence() -> None:
    # point_in_polygon sanity checks (interior, exterior, on-edge, degenerate)
    sq = [(100.0, 100.0), (200.0, 100.0), (200.0, 200.0), (100.0, 200.0)]
    assert navmesh.point_in_polygon(150.0, 150.0, sq) is True
    assert navmesh.point_in_polygon(100.0, 150.0, sq) is True  # on edge
    assert navmesh.point_in_polygon(250.0, 150.0, sq) is False
    assert navmesh.point_in_polygon(150.0, 150.0, [(0, 0), (10, 10)]) is False

    cmap = _make_blank_costmap(name="nogo_test", cell_size=10)

    # Ground-mode nogo wall blocking direct horizontal line y=400..680, x=800..960
    z_ground = cmap.memory.add_nogo(
        [(800, 400), (960, 400), (960, 680), (800, 680)],
        zone_id="",
        mode="ground",
        label="cliff_zone",
    )
    assert z_ground.id == "nogo_1", z_ground

    # Auto-increment id & replace existing id
    z_tmp = cmap.memory.add_nogo([(10, 10), (30, 10), (20, 30)], mode="ground")
    assert z_tmp.id == "nogo_2"
    z_rep = cmap.memory.add_nogo([(15, 15), (35, 15), (25, 35)], zone_id="nogo_2", mode="all", label="replaced")
    assert z_rep.id == "nogo_2" and z_rep.mode == "all" and len(cmap.memory.nogo_zones) == 2
    assert cmap.memory.remove_nogo("nogo_2") is True
    assert cmap.memory.remove_nogo("does_not_exist") is False

    # Validation errors
    try:
        cmap.memory.add_nogo([(0, 0), (10, 10)])
        raise AssertionError("Expected ValueError for <3 vertices")
    except ValueError:
        pass
    try:
        cmap.memory.add_nogo([(0, 0), (10, 0), (5, 10)], mode="water")
        raise AssertionError("Expected ValueError for invalid mode")
    except ValueError:
        pass

    # Ground path must detour around ground-mode nogo
    p_ground = cmap.find_path((600, 540), (1160, 540), mode="ground")
    assert p_ground["ok"] is True, p_ground
    for seg in p_ground["segments"]:
        for sx, sy in _sample_segment_cells(cmap, tuple(seg["from"]), tuple(seg["to"]), step_px=3.0):
            assert cmap.point_in_nogo(sx, sy, mode="ground") is None, (sx, sy, seg)
    # Must have deflected north or south past y=400 or y=680
    ys = [wp[1] for wp in p_ground["waypoints"]]
    assert min(ys) < 400.0 or max(ys) > 680.0, p_ground["waypoints"]

    # Fly path ignores "ground" nogo and crosses straight over (y stays ~540)
    p_fly = cmap.find_path((600, 540), (1160, 540), mode="fly")
    assert p_fly["ok"] is True, p_fly
    assert all(520.0 <= wp[1] <= 560.0 for wp in p_fly["waypoints"]), p_fly["waypoints"]

    # Endpoint rejection in ground mode, allowed in fly mode for ground-only nogo
    p_start_ng = cmap.find_path((880, 540), (1160, 540), mode="ground")
    assert p_start_ng["ok"] is False and p_start_ng["error"] == "start_in_nogo" and p_start_ng["nogo_id"] == "nogo_1", p_start_ng
    p_goal_ng = cmap.find_path((600, 540), (880, 540), mode="ground")
    assert p_goal_ng["ok"] is False and p_goal_ng["error"] == "goal_in_nogo" and p_goal_ng["nogo_id"] == "nogo_1", p_goal_ng
    p_fly_from_ground_ng = cmap.find_path((880, 540), (1160, 540), mode="fly")
    assert p_fly_from_ground_ng["ok"] is True, p_fly_from_ground_ng

    # "all"-mode nogo blocks BOTH ground and fly and rejects endpoints in both modes
    cmap.memory.add_nogo([(800, 400), (960, 400), (960, 680), (800, 680)], zone_id="nogo_1", mode="all", label="airspace_ban")
    p_fly_all = cmap.find_path((600, 540), (1160, 540), mode="fly")
    assert p_fly_all["ok"] is True, p_fly_all
    for seg in p_fly_all["segments"]:
        for sx, sy in _sample_segment_cells(cmap, tuple(seg["from"]), tuple(seg["to"]), step_px=3.0):
            assert cmap.point_in_nogo(sx, sy, mode="fly") is None, (sx, sy, seg)
    p_fly_start_ng = cmap.find_path((880, 540), (1160, 540), mode="fly")
    assert p_fly_start_ng["ok"] is False and p_fly_start_ng["error"] == "start_in_nogo" and p_fly_start_ng["nogo_id"] == "nogo_1", p_fly_start_ng

    # Completely sealed wall splitting map top-to-bottom -> ok=False, error="no_path"
    cmap_sealed = _make_blank_costmap(name="sealed_nogo", cell_size=10)
    cmap_sealed.memory.add_nogo([(850, 0), (950, 0), (950, 1080), (850, 1080)], zone_id="great_wall", mode="all")
    p_sealed = cmap_sealed.find_path((500, 540), (1200, 540), mode="ground")
    assert p_sealed["ok"] is False and p_sealed["error"] == "no_path", p_sealed

    # Save/load persistence + backward-compatible loading of legacy JSON without nogo_zones/push_through
    obs = cmap.memory.record_obstacle(500, 500, radius=24.0, penalty=22.0, reason="rock")
    obs.push_through = True
    with tempfile.TemporaryDirectory() as tmpdir:
        cmap.save(cache_dir=tmpdir)
        loaded = navmesh.CostMap25D.load("nogo_test", cache_dir=tmpdir)
        assert len(loaded.memory.nogo_zones) == 1
        assert loaded.memory.nogo_zones[0].id == "nogo_1"
        assert loaded.memory.nogo_zones[0].mode == "all"
        assert loaded.memory.nogo_zones[0].label == "airspace_ban"
        assert len(loaded.memory.obstacles) == 1 and loaded.memory.obstacles[0].push_through is True

        legacy_path = os.path.join(tmpdir, "legacy_memory.json")
        legacy_data = {
            "obstacles": [
                {"x": 300.0, "y": 400.0, "radius": 24.0, "penalty": 18.0, "hits": 2, "reason": "old_snag", "updated_at": 1700000000.0}
            ],
            "trails": [],
            "portals": [],
        }
        with open(legacy_path, "w", encoding="utf-8") as f:
            json.dump(legacy_data, f)
        legacy_mem = navmesh.ObstacleMemory.load(legacy_path)
        assert len(legacy_mem.obstacles) == 1
        assert legacy_mem.obstacles[0].push_through is False
        assert legacy_mem.obstacles[0].reason == "old_snag"
        assert legacy_mem.nogo_zones == []


def _test_push_through_self_healing() -> None:
    # Build a narrow bridge (y=520..560, 40px tall) between two water/nogo barriers spanning x=700..1100
    cmap = _make_blank_costmap(name="bridge_test", cell_size=10)
    # Full-height barrier except bridge gap y=520..560
    _fill_rect_terrain(cmap, 750, 0, 1050, 520, navmesh.TERRAIN_WATER, 32.0)
    _fill_rect_terrain(cmap, 750, 560, 1050, 1080, navmesh.TERRAIN_WATER, 32.0)
    # Also add nogo polygons reinforcing top and bottom walls
    cmap.memory.add_nogo([(750, 0), (1050, 0), (1050, 515), (750, 515)], zone_id="north_wall", mode="ground")
    cmap.memory.add_nogo([(750, 565), (1050, 565), (1050, 1080), (750, 1080)], zone_id="south_wall", mode="ground")

    # Seal the narrow bridge completely with an online obstacle disc
    cmap.memory.record_obstacle(900.0, 540.0, radius=45.0, penalty=45.0, reason="bridge_snag")
    # Add an unrelated far-away obstacle that does NOT block the bridge
    cmap.memory.record_obstacle(300.0, 200.0, radius=30.0, penalty=45.0, reason="far_snag")

    # allow_push_through=True must detect the sealed bridge and ignore ONLY the bridge obstacle
    p_pt = cmap.find_path((550, 540), (1250, 540), mode="ground", allow_push_through=True)
    assert p_pt["ok"] is True, p_pt
    assert p_pt["push_through_used"] is True, p_pt
    pt_obs = p_pt["push_through_obstacles"]
    assert isinstance(pt_obs, list) and len(pt_obs) == 1, pt_obs
    assert pt_obs[0]["index"] == 0 and pt_obs[0]["reason"] == "bridge_snag", pt_obs

    # allow_push_through=False must NOT report push_through and pays higher obstacle cost
    p_no_pt = cmap.find_path((550, 540), (1250, 540), mode="ground", allow_push_through=False)
    assert p_no_pt["ok"] is True, p_no_pt
    assert p_no_pt["push_through_used"] is False and p_no_pt["push_through_obstacles"] == [], p_no_pt
    assert float(p_pt["total_cost"]) < float(p_no_pt["total_cost"]), (p_pt["total_cost"], p_no_pt["total_cost"])

    # Verify reset_push_through() count and idempotence
    cmap.memory.obstacles[0].push_through = True
    cmap.memory.obstacles[1].push_through = True
    assert cmap.memory.reset_push_through() == 2
    assert all(not o.push_through for o in cmap.memory.obstacles)
    assert cmap.memory.reset_push_through() == 0

    # Detourable obstacle on an open map must NOT falsely trigger push_through
    cmap_open = _make_blank_costmap(name="open_detour_test", cell_size=10)
    _fill_rect_terrain(cmap_open, 400, 520, 1400, 560, navmesh.TERRAIN_ROAD, 1.0)
    cmap_open.memory.record_obstacle(900.0, 540.0, radius=55.0, penalty=45.0, reason="fallen_tree")
    p_open = cmap_open.find_path((450, 540), (1350, 540), mode="ground", allow_push_through=True)
    assert p_open["ok"] is True, p_open
    assert p_open["push_through_used"] is False and p_open["push_through_obstacles"] == [], p_open


def _test_corridor_aware_navigate_and_overlay() -> None:
    # Build a narrow corridor bridge (y=520..540 -> 2 cells = 20px wide, clearance = 10px < 16px => narrow_corridor=True)
    # sealed by an online obstacle disc at (720, 530) so navigate_with_costmap tests:
    # 1) narrow corridor disables sprint & tightens walk_sec <= 2.6
    # 2) push_through gets persisted on the sealing obstacle & saved to *_memory.json
    # 3) actual_track is populated and trace_out writes BOTH PNG and sibling JSON
    cmap = _make_blank_costmap(name="nav_mock_test", cell_size=10)
    _fill_rect_terrain(cmap, 620, 0, 880, 520, navmesh.TERRAIN_WATER, 32.0)
    _fill_rect_terrain(cmap, 620, 540, 880, 1080, navmesh.TERRAIN_WATER, 32.0)
    cmap.memory.record_obstacle(720.0, 530.0, radius=35.0, penalty=40.0, reason="sealed_bridge")
    cmap.memory.add_nogo([(1200, 200), (1300, 200), (1300, 300), (1200, 300)], zone_id="side_nogo", mode="ground")
    cmap.memory.add_portal(400, 800, 500, 800, action="jump", cost=3.0, label="test_jump")

    fake_frame = Image.new("RGB", (1920, 1080), (42, 86, 42))
    approach_calls: list[dict[str, object]] = []
    # Simulated positions along the bridge from (640, 530) to (860, 530)
    sim_positions = iter([(710.0, 530.0), (785.0, 530.0), (860.0, 530.0)])

    def fake_approach_poi(target_bearing, walk_sec, sprint, spam_f, unstuck, abort_fn=None):
        approach_calls.append(
            {"bearing": target_bearing, "walk_sec": walk_sec, "sprint": sprint, "spam_f": spam_f}
        )
        return {"ok": True, "unstuck_count": 0, "hud_after": {"in_world_hud": True}}

    def fake_localize(world_frame, hint_xy=None, search_radius_px=240.0, scale_candidates=(0.55,)):
        nx, ny = next(sim_positions, (860.0, 530.0))
        return {"ok": True, "x": nx, "y": ny, "confidence": 0.92, "matched_scale": 0.55}

    with tempfile.TemporaryDirectory() as tmpdir:
        trace_png = os.path.join(tmpdir, "trace_out.png")
        trace_json = os.path.join(tmpdir, "trace_out.json")

        with (
            mock.patch.object(navmesh, "find_game_window", return_value=object()),
            mock.patch.object(navmesh, "capture_client", return_value=fake_frame),
            mock.patch.object(navmesh.nav_mod, "approach_poi", side_effect=fake_approach_poi),
            mock.patch.object(cmap, "localize_minimap", side_effect=fake_localize),
        ):
            res = navmesh.navigate_with_costmap(
                cmap,
                goal_xy=(860.0, 530.0),
                start_xy=(640.0, 530.0),
                mode="ground",
                max_legs=6,
                arrive_px=20.0,
                sprint=True,
                cache_dir=tmpdir,
                trace_out=trace_png,
                clearance_weight=1.0,
            )

        assert res["ok"] is True and res["arrived"] is True, res
        assert len(approach_calls) >= 1, approach_calls
        # Narrow bridge leg(s) must disable sprint and cap walk_sec <= 2.6
        assert any(call["sprint"] is False for call in approach_calls), approach_calls
        assert all(float(call["walk_sec"]) <= 2.61 for call in approach_calls), approach_calls
        # Sealing obstacle must now have push_through=True both in-memory and persisted on disk
        assert cmap.memory.obstacles[0].push_through is True
        reloaded_mem = navmesh.ObstacleMemory.load(res["memory_path"])
        assert len(reloaded_mem.obstacles) == 1 and reloaded_mem.obstacles[0].push_through is True
        # actual_track populated
        assert len(res["actual_track"]) == len(approach_calls) + 1
        # trace_out PNG & sibling JSON exist and are valid
        assert os.path.isfile(trace_png) and os.path.isfile(trace_json)
        with Image.open(trace_png) as im_trace:
            assert im_trace.mode == "RGB" and im_trace.size == (1920, 1080)
        with open(trace_json, "r", encoding="utf-8") as f:
            tj = json.load(f)
        assert tj["arrived"] is True and tj["map_name"] == "nav_mock_test"
        assert len(tj["actual_track"]) == len(res["actual_track"])
        assert len(tj["planned_waypoints"]) >= 2

        # Direct render_debug_overlay check with show_clearance=True and actual_track
        plan = cmap.find_path((640.0, 530.0), (860.0, 530.0), mode="ground")
        cmap.memory.record_obstacle(450.0, 450.0, radius=25.0, penalty=20.0, reason="active_ring")
        ov_plain = cmap.render_debug_overlay(path_result=plan, mode="ground", show_clearance=False, actual_track=None)
        ov_full = cmap.render_debug_overlay(
            path_result=plan,
            mode="ground",
            show_clearance=True,
            actual_track=[[640.0, 530.0], [750.0, 535.0], [860.0, 530.0]],
        )
        assert isinstance(ov_full, Image.Image) and ov_full.mode == "RGB" and ov_full.size == (1920, 1080)
        # Ensure show_clearance + actual_track visibly alter rendered pixels
        assert not np.array_equal(np.asarray(ov_plain), np.asarray(ov_full))


def _run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, os.path.join(ROOT, "azp.py"), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _test_cli_integration() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        map_png = os.path.join(tmpdir, "syn_map.png")
        bake_prev = os.path.join(tmpdir, "bake_prev.png")
        plan_prev = os.path.join(tmpdir, "plan_prev.png")

        # Create synthetic map with lake + north road
        syn = Image.new("RGB", (1920, 1080), (42, 86, 42))
        dr = ImageDraw.Draw(syn)
        dr.rectangle([820, 420, 1080, 680], fill=(70, 155, 165))
        dr.line([(400, 540), (700, 300), (1220, 300), (1460, 540)], fill=(166, 164, 108), width=26)
        syn.save(map_png)

        # 1. nav-bake --show-clearance --preview
        r_bake = _run_cli(
            ["nav-bake", "--map", map_png, "--name", "cli_test", "--cell", "10", "--cache-dir", tmpdir, "--preview", bake_prev, "--show-clearance"]
        )
        assert r_bake.returncode == 0, (r_bake.stdout, r_bake.stderr)
        j_bake = json.loads(r_bake.stdout)
        assert j_bake["ok"] is True and os.path.isfile(bake_prev), j_bake

        # 2. nav-obstacle nogo-add
        r_add = _run_cli(
            [
                "nav-obstacle",
                "nogo-add",
                "--name",
                "cli_test",
                "--id",
                "cliff_1",
                "--nogo-mode",
                "ground",
                "--poly",
                "900",
                "240",
                "1020",
                "240",
                "1020",
                "360",
                "900",
                "360",
                "--reason",
                "cliff_zone",
                "--cache-dir",
                tmpdir,
            ]
        )
        assert r_add.returncode == 0, (r_add.stdout, r_add.stderr)
        j_add = json.loads(r_add.stdout)
        assert j_add["ok"] is True and j_add["zone"]["id"] == "cliff_1" and j_add["total"] == 1, j_add

        # 3. nav-plan --clearance-weight --show-clearance --preview
        r_plan = _run_cli(
            [
                "nav-plan",
                "--name",
                "cli_test",
                "--start",
                "420",
                "540",
                "--goal",
                "1440",
                "540",
                "--clearance-weight",
                "1.2",
                "--show-clearance",
                "--preview",
                plan_prev,
                "--cache-dir",
                tmpdir,
            ]
        )
        assert r_plan.returncode == 0, (r_plan.stdout, r_plan.stderr)
        j_plan = json.loads(r_plan.stdout)
        assert j_plan["ok"] is True and len(j_plan["clearance_px"]) == len(j_plan["waypoints"]), j_plan
        assert os.path.isfile(plan_prev)
        with Image.open(plan_prev) as im_p:
            assert im_p.mode == "RGB" and im_p.size == (1920, 1080)

        # 4. nav-plan endpoint inside nogo -> start_in_nogo
        r_plan_ng = _run_cli(
            [
                "nav-plan",
                "--name",
                "cli_test",
                "--start",
                "960",
                "300",
                "--goal",
                "1440",
                "540",
                "--cache-dir",
                tmpdir,
            ]
        )
        assert r_plan_ng.returncode == 0, (r_plan_ng.stdout, r_plan_ng.stderr)
        j_plan_ng = json.loads(r_plan_ng.stdout)
        assert j_plan_ng["ok"] is False and j_plan_ng["error"] == "start_in_nogo" and j_plan_ng["nogo_id"] == "cliff_1", j_plan_ng

        # 5. nav-obstacle nogo-del
        r_del = _run_cli(["nav-obstacle", "nogo-del", "--name", "cli_test", "--id", "cliff_1", "--cache-dir", tmpdir])
        assert r_del.returncode == 0, (r_del.stdout, r_del.stderr)
        j_del = json.loads(r_del.stdout)
        assert j_del["ok"] is True and j_del["removed"] is True and j_del["total"] == 0, j_del

        # 6. nav-obstacle add + mark push_through + reset-push-through
        r_obs = _run_cli(
            ["nav-obstacle", "add", "--name", "cli_test", "--xy", "700", "300", "--radius", "30", "--penalty", "35", "--cache-dir", tmpdir]
        )
        assert r_obs.returncode == 0, (r_obs.stdout, r_obs.stderr)
        mem_path = os.path.join(tmpdir, "cli_test_memory.json")
        mem = navmesh.ObstacleMemory.load(mem_path)
        mem.obstacles[0].push_through = True
        mem.save(mem_path)

        r_reset = _run_cli(["nav-obstacle", "reset-push-through", "--name", "cli_test", "--cache-dir", tmpdir])
        assert r_reset.returncode == 0, (r_reset.stdout, r_reset.stderr)
        j_reset = json.loads(r_reset.stdout)
        assert j_reset["ok"] is True and j_reset["reset_count"] == 1, j_reset
        assert navmesh.ObstacleMemory.load(mem_path).obstacles[0].push_through is False

        # 7. nav-goto --help exposes new flags
        r_help = _run_cli(["nav-goto", "--help"])
        assert r_help.returncode == 0, (r_help.stdout, r_help.stderr)
        assert "--clearance-weight" in r_help.stdout and "--trace-out" in r_help.stdout, r_help.stdout


def _test_minimap_localization_guards() -> None:
    """Verify DoG terrain matching, blue+white icon masking, sub-pixel peak, margin & split-half guards."""
    from azp import minimap as azp_minimap

    # 1. Build a rich non-repeating synthetic 1920x1080 terrain map (varied roads, rivers, rocky patches)
    rng = np.random.default_rng(42)
    syn = np.full((1080, 1920, 3), (44, 88, 46), dtype=np.uint8)
    syn_im = Image.fromarray(syn)
    dr = ImageDraw.Draw(syn_im)
    # Distinct curved rivers, diagonal roads & unique landmarks around (920, 520)
    dr.line([(740, 360), (880, 470), (960, 520), (1100, 440)], fill=(172, 168, 112), width=18)
    dr.line([(820, 660), (915, 540), (1040, 620)], fill=(65, 142, 158), width=22)
    dr.ellipse([865, 455, 910, 495], fill=(118, 122, 118))
    dr.polygon([(945, 470), (995, 495), (965, 545)], fill=(158, 152, 102))
    dr.rectangle([830, 525, 875, 570], fill=(75, 130, 82))
    # Add diverse background terrain elsewhere so global search has realistic distractors
    for _ in range(45):
        x0 = int(rng.integers(120, 1780))
        y0 = int(rng.integers(120, 940))
        rad = int(rng.integers(16, 48))
        col = tuple(int(c) for c in rng.integers(55, 165, size=3))
        dr.ellipse([x0 - rad, y0 - rad, x0 + rad, y0 + rad], fill=col)

    cmap = navmesh.CostMap25D.bake_from_image(syn_im, name="loc_guard_map", cell_size=10)
    srgb = cmap.map_rgb_small
    assert srgb is not None

    # Create a world frame whose minimap matches (920, 520) at scale=0.65 (ts = round(128*0.65) = 83 -> half-res 41.5 radius)
    # In half-res map_rgb_small, (920, 520) is (460, 260)
    ts_gt = 84
    half_gt = ts_gt // 2
    patch = srgb[260 - half_gt : 260 + half_gt, 460 - half_gt : 460 + half_gt]
    mm_clean = np.asarray(Image.fromarray(patch).resize((128, 128), Image.Resampling.BILINEAR))
    world_arr = np.full((1080, 1920, 3), (30, 40, 35), dtype=np.uint8)
    cx, cy = azp_minimap.MM_CX, azp_minimap.MM_CY
    world_arr[cy - 64 : cy + 64, cx - 64 : cx + 64] = mm_clean
    # Overlay golden center arrow, bright white POI, and vivid blue quest lotus icon
    world_arr[cy - 7 : cy + 8, cx - 7 : cx + 8] = (242, 200, 62)
    world_arr[cy - 34 : cy - 22, cx + 22 : cx + 34] = (246, 246, 246)
    world_arr[cy + 18 : cy + 32, cx - 34 : cx - 20] = (32, 138, 248)

    res_ok = cmap.localize_minimap(Image.fromarray(world_arr), scale_candidates=(0.45, 0.55, 0.65, 0.78))
    assert res_ok["ok"] is True, res_ok
    assert res_ok["halves_verified"] is True, res_ok
    assert res_ok["rejected_reason"] is None, res_ok
    assert float(res_ok["peak_margin"]) >= 0.15, res_ok
    assert abs(float(res_ok["x"]) - 920.0) <= 6.0 and abs(float(res_ok["y"]) - 520.0) <= 6.0, res_ok

    # Same frame resized to 1280x720 (CloudShell 720p) should still localize accurately
    res_720 = cmap.localize_minimap(
        Image.fromarray(world_arr).resize((1280, 720), Image.Resampling.BILINEAR),
        scale_candidates=(0.45, 0.55, 0.65, 0.78),
    )
    assert res_720["ok"] is True and res_720["halves_verified"] is True, res_720
    assert abs(float(res_720["x"]) - 920.0) <= 8.0 and abs(float(res_720["y"]) - 520.0) <= 8.0, res_720

    # 2. Ambiguous periodic terrain (identical repeated tiles) must be rejected via peak_margin
    tile = patch.copy()
    th, tw = tile.shape[:2]
    rep_small = np.tile(tile, (540 // th + 1, 960 // tw + 1, 1))[:540, :960]
    cmap_rep = _make_blank_costmap(name="rep_map", cell_size=10)
    cmap_rep.map_rgb_small = rep_small
    res_rep = cmap_rep.localize_minimap(Image.fromarray(world_arr), scale_candidates=(0.65,))
    assert res_rep["ok"] is False and res_rep["rejected_reason"] == "ambiguous_peak", res_rep

    # 3. Mismatched halves (left half from (920, 520), right half from (400, 300)) must fail split-half check
    patch_other = srgb[150 - half_gt : 150 + half_gt, 200 - half_gt : 200 + half_gt]
    mm_other = np.asarray(Image.fromarray(patch_other).resize((128, 128), Image.Resampling.BILINEAR))
    mm_split = mm_clean.copy()
    mm_split[:, 64:] = mm_other[:, 64:]
    split_arr = np.full((1080, 1920, 3), (30, 40, 35), dtype=np.uint8)
    split_arr[cy - 64 : cy + 64, cx - 64 : cx + 64] = mm_split
    res_split = cmap.localize_minimap(Image.fromarray(split_arr), scale_candidates=(0.65,))
    assert res_split["ok"] is False, res_split
    assert res_split["halves_verified"] is False, res_split
    assert res_split["rejected_reason"] in ("halves_disagree", "ambiguous_peak", "low_confidence"), res_split


def run_tests() -> None:
    _test_edt_clearance_and_corridor_routing()
    _test_string_pulling_and_commit_dist()
    _test_nogo_zones_and_persistence()
    _test_push_through_self_healing()
    _test_corridor_aware_navigate_and_overlay()
    _test_minimap_localization_guards()
    _test_cli_integration()
    print("ALL_NAVMESH_TESTS_PASSED")


if __name__ == "__main__":
    run_tests()
