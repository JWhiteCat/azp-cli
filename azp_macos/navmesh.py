"""2.5D world-map costmap, A* pathfinding, online obstacle memory, and macOS closed-loop navigator.

Re-exports all shared pure 2.5D costmap/memory/planner/localization symbols from ``azp.navmesh``
(with zero Win32 imports) and provides the macOS web-cloud ``navigate_with_costmap`` runner.
"""
from __future__ import annotations

import json
import math
import os
from typing import Dict, List, Optional, Tuple

from azp.navmesh import (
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
    CostMap25D,
    NoGoZone,
    ObstacleMemory,
    ObstacleRecord,
    PortalEdge,
    TrailRecord,
    _downsample_mean,
    _strip_debug_gridlines,
    point_in_polygon,
)

from . import nav as nav_mod
from . import vision
from .bridge import BridgeClient
from .web_win import capture_canvas_pil


def navigate_with_costmap(
    cmap: CostMap25D,
    goal_xy: Tuple[float, float],
    start_xy: Optional[Tuple[float, float]] = None,
    mode: str = "ground",
    max_legs: int = 12,
    arrive_px: float = 28.0,
    sprint: bool = True,
    spam_f: bool = True,
    mount: bool = False,
    cache_dir: str = DEFAULT_CACHE_DIR,
    abort_fn=None,
    client: Optional[BridgeClient] = None,
    trace_out: Optional[str] = None,
    clearance_weight: float = 1.0,
) -> Dict[str, object]:
    """Closed-loop corridor-aware A* navigator with online obstacle learning, push-through & trace export."""
    from . import actions as act_mod

    c = client or BridgeClient()
    if abort_fn is not None and abort_fn():
        return {"ok": False, "arrived": False, "aborted": True, "stop_reason": "user_takeover", "history": [], "actual_track": []}
    cur_xy = start_xy
    if cur_xy is None:
        img0 = capture_canvas_pil(c)[0]
        loc = cmap.localize_minimap(img0)
        if not loc["ok"]:
            return {"ok": False, "error": "initial_localization_failed", "localization": loc}
        cur_xy = (float(loc["x"]), float(loc["y"]))

    # Calibrated speeds on default 1920x1080 map zoom:
    # ground sprint (~34 px/s), Wolf mount (~1.75x), flying cruise (~30 px/s steady / ~45 px/s with Shift dash)
    is_fly_mode = mode == "fly"
    if is_fly_mode:
        eff_px_per_sec = max(cmap.px_per_sec * (1.35 if sprint else 0.90), 45.0 if sprint else 30.0)
    else:
        eff_px_per_sec = cmap.px_per_sec * (1.75 if mount else 1.0)
    mounted = False

    history: List[Dict[str, object]] = []
    actual_track: List[List[float]] = [[round(cur_xy[0], 1), round(cur_xy[1], 1)]]
    initial_plan: Optional[Dict[str, object]] = None
    arrived = False
    obstacles_added = 0
    path_error: Optional[str] = None
    stop_reason: Optional[str] = None

    for leg_idx in range(max_legs):
        if abort_fn is not None and abort_fn():
            stop_reason = "user_takeover"
            break
        dist_goal = math.hypot(goal_xy[0] - cur_xy[0], goal_xy[1] - cur_xy[1])
        if dist_goal <= arrive_px:
            arrived = True
            break
        plan = cmap.find_path(cur_xy, goal_xy, mode=mode, smooth=True, clearance_weight=clearance_weight)
        if not plan.get("ok") or not plan.get("segments"):
            path_error = str(plan.get("error") or "path_failed")
            stop_reason = "path_failed"
            break
        if initial_plan is None:
            initial_plan = plan
        # Persist push_through flags so subsequent legs/runs don't deadlock on sealed bottlenecks
        for pt_item in plan.get("push_through_obstacles") or []:  # type: ignore[union-attr]
            pt_idx = pt_item.get("index") if isinstance(pt_item, dict) else pt_item
            if isinstance(pt_idx, int) and 0 <= pt_idx < len(cmap.memory.obstacles):
                cmap.memory.obstacles[pt_idx].push_through = True
        seg = plan["segments"][0]  # type: ignore[index]
        narrow = bool(seg.get("narrow_corridor", False))
        seg_arrive_r = float(seg.get("arrive_radius_px", arrive_px))
        leg_sprint = False if narrow else sprint
        bearing = float(seg["bearing_deg"])
        leg_speed = eff_px_per_sec * (0.72 if (narrow and not is_fly_mode) else 1.0)
        seg_sec = float(seg["dist_px"]) / max(1.0, leg_speed)
        max_leg_sec = 2.6 if (narrow and not is_fly_mode) else (4.5 if is_fly_mode else 6.5)
        walk_sec = min(max_leg_sec, max(0.5 if narrow else 0.6, seg_sec))
        if abort_fn is not None and abort_fn():
            stop_reason = "user_takeover"
            break
        if mount and not is_fly_mode and not mounted:
            act_mod.mount(c)
            mounted = True
        if is_fly_mode:
            res = nav_mod.fly_to_bearing(
                c,
                target_bearing=bearing,
                fly_sec=walk_sec,
                climb_sec=2.6 if leg_idx == 0 else 0.0,
                boost=leg_sprint,
                land=False,
                abort_fn=abort_fn,
            )
        else:
            res = nav_mod.approach_poi(
                c,
                target_bearing=bearing,
                walk_sec=walk_sec,
                sprint=leg_sprint,
                spam_f=spam_f and (not mounted),
                unstuck=True,
                abort_fn=abort_fn,
            )
        stop_reason = nav_mod.action_stop_reason(res, "navigation_failed")
        if stop_reason is None and abort_fn is not None and abort_fn():
            stop_reason = "user_takeover"
        if stop_reason is not None:
            history.append({"leg": leg_idx, "stop_reason": stop_reason, "result": res, "seg": seg})
            break
        if is_fly_mode:
            mounted = True

        # Predict new position & refine via local minimap match
        rad = math.radians(bearing)
        pred_x = cur_xy[0] + math.sin(rad) * min(float(seg["dist_px"]), walk_sec * leg_speed)
        pred_y = cur_xy[1] - math.cos(rad) * min(float(seg["dist_px"]), walk_sec * leg_speed)
        img_after = capture_canvas_pil(c)[0]
        hud_after = res.get("hud_after") or vision.check_hud_state(img_after)
        search_rad = max(72.0, min(180.0, walk_sec * leg_speed * 1.45))
        max_phys_jump = max(55.0, walk_sec * leg_speed * 1.75)
        loc_after = cmap.localize_minimap(img_after, hint_xy=(pred_x, pred_y), search_radius_px=search_rad)
        loc_jump = (
            math.hypot(float(loc_after["x"]) - cur_xy[0], float(loc_after["y"]) - cur_xy[1])
            if loc_after.get("ok")
            else 1e9
        )
        localized = bool(loc_after["ok"] and float(loc_after["confidence"]) >= 0.46 and loc_jump <= max_phys_jump)
        if localized:
            new_xy = (float(loc_after["x"]), float(loc_after["y"]))
        else:
            # Fallback to dead-reckoning (discounted if unstuck fired)
            scale = 0.35 if int(res.get("unstuck_count", 0)) > 0 else 0.85
            new_xy = (
                cur_xy[0] + (pred_x - cur_xy[0]) * scale,
                cur_xy[1] + (pred_y - cur_xy[1]) * scale,
            )
        moved_px = math.hypot(new_xy[0] - cur_xy[0], new_xy[1] - cur_xy[1])
        snagged = int(res.get("unstuck_count", 0)) > 0 or (walk_sec >= 1.5 and moved_px < 12.0)
        if snagged:
            # Stamp obstacle slightly ahead of where we stalled so next A* leg routes cleanly around it
            obs_x = new_xy[0] + math.sin(rad) * 18.0
            obs_y = new_xy[1] - math.cos(rad) * 18.0
            cmap.memory.record_obstacle(obs_x, obs_y, radius=26.0, penalty=20.0, reason="nav_stuck")
            obstacles_added += 1
        elif localized and moved_px >= 14.0:
            # Reinforce passable terrain only after a measured location update.
            cmap.memory.record_passable((cur_xy[0] + new_xy[0]) * 0.5, (cur_xy[1] + new_xy[1]) * 0.5)
            cmap.memory.record_passable(new_xy[0], new_xy[1])
        history.append(
            {
                "leg": leg_idx,
                "from": [round(cur_xy[0], 1), round(cur_xy[1], 1)],
                "to": [round(new_xy[0], 1), round(new_xy[1], 1)],
                "target_seg": seg,
                "narrow_corridor": narrow,
                "leg_sprint": leg_sprint,
                "arrive_radius_px": round(seg_arrive_r, 1),
                "moved_px": round(moved_px, 1),
                "snagged": snagged,
                "loc_conf": loc_after.get("confidence"),
                "localized": localized,
            }
        )
        cur_xy = new_xy
        actual_track.append([round(cur_xy[0], 1), round(cur_xy[1], 1)])
        if not hud_after.get("in_world_hud", True):
            stop_reason = "non_world_hud"
            # Triggered repair dialog / tutorial / revive / cutscene — stop safely and classify anomaly
            try:
                from . import ocr_tpl

                history[-1]["anomaly"] = ocr_tpl.detect_screen_anomaly(img_after, use_ocr=ocr_tpl.is_ocr_available())
            except Exception:
                pass
            break

    if stop_reason is None and abort_fn is not None and abort_fn():
        stop_reason = "user_takeover"
    if stop_reason is None:
        if is_fly_mode and mounted:
            landing = nav_mod.safe_land(c, dismount=True, abort_fn=abort_fn)
            stop_reason = nav_mod.action_stop_reason(landing, "landing_failed")
        elif mounted:
            act_mod.mount(c)

    # Persist any learned obstacles, push-through flags & proven trails
    mem_path = os.path.join(cache_dir, f"{cmap.name}_memory.json")
    cmap.memory.save(mem_path)

    final_dist = math.hypot(goal_xy[0] - cur_xy[0], goal_xy[1] - cur_xy[1])
    if stop_reason is None and final_dist <= arrive_px:
        arrived = True
    stop_reason = stop_reason or ("arrived" if arrived else "max_legs_reached")

    trace_json_path: Optional[str] = None
    if trace_out:
        cmap.render_debug_overlay(
            path_result=initial_plan,
            mode=mode,
            out_path=trace_out,
            show_clearance=True,
            actual_track=actual_track,
        )
        trace_json_path = os.path.splitext(trace_out)[0] + ".json"
        os.makedirs(os.path.dirname(os.path.abspath(trace_json_path)), exist_ok=True)
        trace_payload = {
            "map_name": cmap.name,
            "mode": mode,
            "start_xy": actual_track[0] if actual_track else None,
            "goal_xy": [round(float(goal_xy[0]), 1), round(float(goal_xy[1]), 1)],
            "arrived": arrived,
            "error": path_error,
            "stop_reason": stop_reason,
            "dist_to_goal_px": round(final_dist, 1),
            "legs_run": len(history),
            "obstacles_added": obstacles_added,
            "planned_waypoints": (initial_plan or {}).get("waypoints", []),
            "planned_clearance_px": (initial_plan or {}).get("clearance_px", []),
            "actual_track": actual_track,
            "history": history,
        }
        with open(trace_json_path, "w", encoding="utf-8") as f:
            json.dump(trace_payload, f, ensure_ascii=False, indent=2)

    if path_error is not None:
        out_err: Dict[str, object] = {
            "ok": False,
            "error": "path_failed",
            "stop_reason": stop_reason,
            "plan_error": path_error,
            "cur_xy": [round(cur_xy[0], 1), round(cur_xy[1], 1)],
            "actual_track": actual_track,
            "memory_path": mem_path,
            "history": history,
        }
        if trace_out:
            out_err["trace_out"] = trace_out
            out_err["trace_json"] = trace_json_path
        return out_err

    out: Dict[str, object] = {
        "ok": arrived and stop_reason == "arrived",
        "arrived": arrived,
        "stop_reason": stop_reason,
        "aborted": stop_reason == "user_takeover",
        "mount": mount,
        "final_xy": [round(cur_xy[0], 1), round(cur_xy[1], 1)],
        "dist_to_goal_px": round(final_dist, 1),
        "legs_run": len(history),
        "obstacles_added": obstacles_added,
        "memory_path": mem_path,
        "actual_track": actual_track,
        "history": history,
    }
    if trace_out:
        out["trace_out"] = trace_out
        out["trace_json"] = trace_json_path
    return out


__all__ = [
    "BridgeClient",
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
    "capture_canvas_pil",
    "nav_mod",
    "navigate_with_costmap",
    "point_in_polygon",
    "vision",
]
