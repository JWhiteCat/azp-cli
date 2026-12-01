"""Autonomous closed-loop minimap POI hunter decomposed into readable step handlers."""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from . import actions
from . import input_ctl as ctl
from . import minimap
from . import ocr_tpl
from . import rewards
from . import vision
from .win import GameWindow, capture_client, focus_game


@dataclass
class _HuntState:
    stats: Dict[str, int] = field(
        default_factory=lambda: {
            "puzzles_solved": 0,
            "facilities_built": 0,
            "interacts_looted": 0,
            "combats_won": 0,
            "flight_climbs": 0,
            "recoveries": 0,
            "pois_skipped": 0,
            "tab_scans": 0,
        }
    )
    stalled_streak: int = 0
    last_bearing: Optional[float] = None
    last_dist: Optional[float] = None
    skip_f_once: bool = False
    puzzle_failed_here: bool = False
    skipped_pois: List[tuple[float, float]] = field(default_factory=list)


def _ang_diff(a: float, b: float) -> float:
    return abs(((a - b + 180.0) % 360.0) - 180.0)


def _is_poi_skipped(poi: Dict[str, object], skipped_pois: List[tuple[float, float]]) -> bool:
    b = float(poi["bearing_deg"])
    d = float(poi["dist_px"])
    for sb, sd in skipped_pois:
        if _ang_diff(b, sb) < 28.0 and abs(d - sd) < 18.0:
            return True
    return False


def _save_step_snap(gw: GameWindow, snap_dir: Optional[str], step_idx: int, tag: str) -> None:
    if snap_dir:
        capture_client(gw=gw).save(os.path.join(snap_dir, f"hunt_{step_idx:02d}_{tag}.png"))


def _wait_for_idle_window(monitor, idle_sec: float) -> bool:
    t_wait = time.time()
    max_wait = max(30.0, idle_sec * 3.0)
    while monitor.physical_idle_seconds() < idle_sec:
        if time.time() - t_wait > max_wait:
            return False
        time.sleep(0.5)
    return True


def _handle_anomaly_recovery(gw: GameWindow, state: _HuntState, entry: Dict[str, object]) -> None:
    rec = ocr_tpl.recover_anomaly(auto_confirm_repair=True)
    state.stats["recoveries"] += 1
    entry["action"] = "recover"
    entry["result"] = rec
    if rec.get("executed") in ("closed_build_panel", "built_and_closed", "cancelled_dialog"):
        state.skip_f_once = True
    if not vision.check_hud_state(capture_client(gw=gw))["in_world_hud"]:
        hud_after = vision.check_hud_state(capture_client(gw=gw))
        hp_r = float(hud_after.get("hp_bright_ratio", 0.0))
        if 0.35 < hp_r < 0.88:
            # Ground-mounted state hides Q/E/R combat bar while keeping the live HP bar (~0.50-0.75);
            # bright full-screen UI menus (e.g. 日渡尘影) have hp_bright_ratio >= 0.90 and need Esc.
            ctl.tap("t", hold=0.06, after=0.7)
            entry["dismounted"] = True
            if not vision.check_hud_state(capture_client(gw=gw))["in_world_hud"]:
                rewards.dismiss_reward(clicks=2)
                ctl.tap("esc", hold=0.06, after=0.5)
        else:
            rewards.dismiss_reward(clicks=2)
            ctl.tap("esc", hold=0.06, after=0.5)


def _handle_combat_step(
    gw: GameWindow,
    state: _HuntState,
    entry: Dict[str, object],
    abort_fn: Callable[[], bool],
    snap_dir: Optional[str],
    step_idx: int,
) -> None:
    res = actions.combat_burst(duration=14.0, switch_chars=True, abort_fn=abort_fn)
    state.stats["combats_won"] += 1
    entry["action"] = "combat"
    entry["result"] = res
    state.stalled_streak = 0
    _save_step_snap(gw, snap_dir, step_idx, "combat")


def _handle_puzzle_step(
    gw: GameWindow,
    state: _HuntState,
    entry: Dict[str, object],
    snap_dir: Optional[str],
    step_idx: int,
) -> None:
    from . import nav

    # Fast path: single Q solves auto-matched glowing puzzles; re-check after CD so temporary
    # skill-cooldown dimming at t=2.8s is never mistaken for a solve.
    ctl.tap("q", hold=0.06, after=2.8)
    hud_q = vision.check_hud_state(capture_client(gw=gw))
    if hud_q["in_world_hud"] and not hud_q["near_kibo_puzzle"]:
        time.sleep(1.8)
        hud_q = vision.check_hud_state(capture_client(gw=gw))
    if hud_q["in_world_hud"] and hud_q["near_kibo_puzzle"]:
        puz_res = nav.solve_puzzle_auto()
        solved = bool(puz_res.get("ok"))
    else:
        puz_res = {"ok": True, "solved_by": "quick_q"}
        solved = True
    actions.interact_spam(taps=6, interval=0.18)
    rewards.dismiss_reward(clicks=2)
    if solved:
        state.stats["puzzles_solved"] += 1
        state.puzzle_failed_here = False
    else:
        state.puzzle_failed_here = True
    entry["action"] = "solve_puzzle"
    entry["result"] = puz_res
    state.stalled_streak = 0
    _save_step_snap(gw, snap_dir, step_idx, "puzzle")


def _handle_interact_step(
    gw: GameWindow,
    img,
    state: _HuntState,
    entry: Dict[str, object],
    snap_dir: Optional[str],
    step_idx: int,
) -> bool:
    """Handle an active [F] prompt; return True if consumed, False to fall through to POI movement."""
    f_info = ocr_tpl.read_interact_prompt(img)
    cat = str(f_info.get("category", "unknown"))
    if cat in ("built_facility", "gather"):
        # Already-built Booster Facility or ambient flower/shrub gatherable: do not stall, walk to POI instead
        state.skip_f_once = True
        return False
    if cat == "facility":
        f_res = rewards.build_booster_facility()
        if f_res.get("ok"):
            state.stats["facilities_built"] += 1
        state.skip_f_once = True
        entry["action"] = "build_facility"
        entry["result"] = f_res
        state.stalled_streak = 0
        _save_step_snap(gw, snap_dir, step_idx, cat)
        return True

    actions.interact_spam(taps=6, interval=0.18)
    rewards.dismiss_reward(clicks=2)
    state.stats["interacts_looted"] += 1
    entry["action"] = f"interact_{cat}"
    entry["prompt"] = f_info.get("primary")
    state.stalled_streak = 0
    _save_step_snap(gw, snap_dir, step_idx, cat)
    return True


def _handle_poi_movement(
    img,
    state: _HuntState,
    entry: Dict[str, object],
    *,
    max_dist: float,
    allow_fly: bool,
    abort_fn: Callable[[], bool],
) -> Optional[str]:
    """Select the nearest unfinished minimap POI and approach by foot or 3D flight.

    Returns a stop_reason string when the hunt loop should terminate, or ``None`` to continue.
    """
    from . import nav

    all_pois = [p for p in minimap.detect_minimap_pois(img) if (not p["completed"]) and float(p["dist_px"]) <= max_dist]
    if not all_pois:
        return "no_more_pois"

    pois = [p for p in all_pois if not _is_poi_skipped(p, state.skipped_pois)]
    if not pois:
        entry["action"] = "all_pois_unreachable"
        return "poi_unreachable"

    target = pois[0]
    bearing = float(target["bearing_deg"])
    dist_px = float(target["dist_px"])
    entry["target_poi"] = target

    same_dir = state.last_bearing is not None and _ang_diff(bearing, state.last_bearing) < 35.0
    if same_dir and state.last_dist is not None and (state.last_dist - dist_px) < 6.0:
        state.stalled_streak += 1
    elif not same_dir:
        state.stalled_streak = 0

    if state.stalled_streak >= 3:
        state.skipped_pois.append((bearing, dist_px))
        state.stats["pois_skipped"] += 1
        state.stalled_streak = 0
        state.last_bearing = None
        state.last_dist = None
        entry["action"] = "skip_unreachable_poi"
        if len(pois) <= 1:
            return "poi_unreachable"
        return None

    if state.stalled_streak >= 1 and allow_fly and dist_px >= 16.0:
        # Escalate over cliff/rock/ledge obstruction via step-back + W+Space 3D flight
        back_deg = (bearing + 180.0) % 360.0
        nav.approach_poi(
            target_bearing=back_deg,
            walk_sec=0.85,
            sprint=False,
            spam_f=False,
            unstuck=False,
            abort_fn=abort_fn,
        )
        fly_sec = min(2.2, max(0.6, dist_px / 28.0))
        f_res = nav.fly_to_bearing(
            target_bearing=bearing,
            fly_sec=fly_sec,
            climb_sec=3.8,
            boost=False,
            land=True,
            abort_fn=abort_fn,
        )
        state.stats["flight_climbs"] += 1
        state.puzzle_failed_here = False
        entry["action"] = "fly_climb_poi"
        entry["result"] = {"ok": f_res.get("ok"), "aborted_hazard": f_res.get("aborted_hazard")}
        if f_res.get("aborted_hazard"):
            return "hazard_vignette"
    else:
        walk_sec = min(3.0, max(0.7, dist_px / 18.0))
        a_res = nav.approach_poi(
            target_bearing=bearing,
            walk_sec=walk_sec,
            sprint=(dist_px > 26.0),
            spam_f=not state.skip_f_once,
            unstuck=True,
            abort_fn=abort_fn,
        )
        state.skip_f_once = False
        state.puzzle_failed_here = False
        entry["action"] = "walk_to_poi"
        entry["unstuck_count"] = a_res.get("unstuck_count", 0)
        if a_res.get("aborted"):
            return "user_takeover"

    state.last_bearing = bearing
    state.last_dist = dist_px
    return None


def hunt_pois(
    steps: int = 12,
    max_dist: float = 72.0,
    allow_fly: bool = True,
    idle_sec: float = 0.0,
    snap_dir: Optional[str] = None,
) -> Dict[str, object]:
    """Autonomous closed-loop minimap POI hunter: approach, cliff-climb via flight, solve puzzles, build facilities, fight & loot.

    When ``idle_sec > 0``, uses ``coop.PhysicalInputMonitor`` to wait until the PC is physically idle
    and aborts cleanly within ~30ms whenever the user touches keyboard or mouse.
    """
    if snap_dir:
        os.makedirs(snap_dir, exist_ok=True)

    monitor = None
    if idle_sec > 0:
        from . import coop

        monitor = coop.PhysicalInputMonitor().start()

    def _should_abort() -> bool:
        if monitor is None:
            return False
        return monitor.physical_idle_seconds() < 0.8

    log: List[Dict[str, object]] = []
    state = _HuntState()
    stop_reason = "completed"

    try:
        if monitor is not None and not _wait_for_idle_window(monitor, idle_sec):
            return {"ok": False, "stop_reason": "user_active_timeout", "stats": state.stats, "log": log}

        gw = focus_game()
        for step_idx in range(1, max(1, steps) + 1):
            if _should_abort():
                stop_reason = "user_takeover"
                break

            img = capture_client(gw=gw)
            hud = vision.check_hud_state(img)
            entry: Dict[str, object] = {"step": step_idx, "hud": hud}

            if hud["loading"]:
                time.sleep(1.5)
                entry["action"] = "wait_loading"
                log.append(entry)
                continue

            if hud.get("hazard_vignette"):
                entry["action"] = "hazard_abort"
                log.append(entry)
                stop_reason = "hazard_vignette"
                break

            if not hud["in_world_hud"]:
                _handle_anomaly_recovery(gw, state, entry)
                log.append(entry)
                continue

            if hud["in_world_hud"] and not hud["in_combat"] and (step_idx == 1 or step_idx % 4 == 0):
                ctl.tap("tab", hold=0.05, after=0.55)
                state.stats["tab_scans"] += 1
                img = capture_client(gw=gw)
                hud = vision.check_hud_state(img)
                entry["hud"] = hud

            if hud["in_combat"]:
                _handle_combat_step(gw, state, entry, _should_abort, snap_dir, step_idx)
                log.append(entry)
                continue

            if hud["near_kibo_puzzle"] and not state.puzzle_failed_here:
                _handle_puzzle_step(gw, state, entry, snap_dir, step_idx)
                log.append(entry)
                continue

            if hud["has_interact_f"] and not state.skip_f_once:
                if _handle_interact_step(gw, img, state, entry, snap_dir, step_idx):
                    log.append(entry)
                    continue

            reason = _handle_poi_movement(
                img,
                state,
                entry,
                max_dist=max_dist,
                allow_fly=allow_fly,
                abort_fn=_should_abort,
            )
            if reason is not None:
                if "action" in entry:
                    log.append(entry)
                stop_reason = reason
                break

            log.append(entry)
    finally:
        ctl.release_movement_keys()
        if monitor is not None:
            monitor.stop()

    return {
        "ok": stop_reason in ("completed", "no_more_pois"),
        "stop_reason": stop_reason,
        "steps_run": len(log),
        "stats": state.stats,
        "log": log,
    }


def tab_scan_markers(
    kinds: tuple[str, ...] = ("chest", "challenge", "wumi", "egg"),
    ocr_distance: bool = False,
    wait_sec: float = 0.65,
    press_tab: bool = True,
) -> Dict[str, object]:
    """Trigger the in-game Tab exploration sonar scan and detect 3D floating markers + steering deltas."""
    gw = focus_game()
    if press_tab:
        ctl.tap("tab", hold=0.05, after=wait_sec)
    img = capture_client(gw=gw)
    hud = vision.check_hud_state(img)
    markers = list(ocr_tpl.detect_floating_markers(img, kinds=kinds, use_ocr=ocr_distance))
    markers.sort(key=lambda m: (m["distance_m"] if m.get("distance_m") is not None else 9999, abs(float(m.get("err_x", 0.0)))))
    return {
        "ok": True,
        "count": len(markers),
        "markers": markers,
        "hud": hud,
        "pois": minimap.detect_minimap_pois(img),
    }


def tab_loot_loop(
    steps: int = 8,
    kinds: tuple[str, ...] = ("chest", "wumi"),
    max_turn_dx: int = 420,
    snap_dir: Optional[str] = None,
) -> Dict[str, object]:
    """Closed-loop Tab-sonar 3D marker chaser: scans nearby chests/Wumi, steers via err_x, loots & clears mobs.

    Strictly avoids Kibo capture (never touches G).
    """
    if snap_dir:
        os.makedirs(snap_dir, exist_ok=True)

    gw = focus_game()
    log: List[Dict[str, object]] = []
    stats = {"looted": 0, "combats": 0, "scans": 0, "recoveries": 0, "unstucks": 0, "climbs": 0, "puzzles": 0}
    no_marker_turns = 0
    stop_reason = "completed"
    prev_chase_img = None
    prev_target_xy: Optional[tuple[float, float]] = None
    marker_stall_count = 0
    last_tab_ts = 0.0
    puzzle_failed_here = False

    try:
        for step_idx in range(1, max(1, steps) + 1):
            img = capture_client(gw=gw)
            hud = vision.check_hud_state(img)
            entry: Dict[str, object] = {"step": step_idx, "hud": hud}

            if hud["loading"]:
                time.sleep(1.5)
                entry["action"] = "wait_loading"
                log.append(entry)
                continue

            if hud.get("hazard_vignette"):
                entry["action"] = "hazard_abort"
                log.append(entry)
                stop_reason = "hazard_vignette"
                break

            if not hud["in_world_hud"]:
                hp_r = float(hud.get("hp_bright_ratio", 0.0))
                if 0.35 < hp_r < 0.88:
                    # Ground-mounted state hides Q/E/R combat bar while keeping the live HP bar (~0.50-0.75);
                    # bright full-screen UI menus (hp_bright_ratio >= 0.90) fall through to Esc recovery.
                    ctl.tap("t", hold=0.06, after=0.7)
                    if vision.check_hud_state(capture_client(gw=gw))["in_world_hud"]:
                        entry["action"] = "dismount_ground"
                        log.append(entry)
                        continue
                if vision.is_reward_popup(img):
                    rewards.dismiss_reward(clicks=2)
                    stats["looted"] += 1
                    entry["action"] = "dismiss_reward"
                    log.append(entry)
                    continue
                rec = ocr_tpl.recover_anomaly(auto_confirm_repair=False)
                stats["recoveries"] += 1
                entry["action"] = "recover"
                entry["result"] = rec
                if not vision.check_hud_state(capture_client(gw=gw))["in_world_hud"]:
                    rewards.dismiss_reward(clicks=2)
                    ctl.tap("esc", hold=0.06, after=0.45)
                log.append(entry)
                continue

            if hud["in_combat"]:
                res = actions.combat_burst(duration=14.0, switch_chars=False)
                stats["combats"] += 1
                entry["action"] = "combat"
                entry["result"] = res
                log.append(entry)
                continue

            if not hud["near_kibo_puzzle"]:
                puzzle_failed_here = False
            elif not puzzle_failed_here:
                from . import nav

                res = nav.solve_puzzle_auto()
                if res.get("ok"):
                    stats["puzzles"] += 1
                    actions.interact_spam(taps=5, interval=0.18)
                    rewards.dismiss_reward(clicks=2)
                else:
                    puzzle_failed_here = True
                entry["action"] = "solve_puzzle"
                entry["result"] = res
                log.append(entry)
                continue

            if hud["has_interact_f"]:
                f_info = ocr_tpl.read_interact_prompt(img)
                cat = str(f_info.get("category", "unknown"))
                if cat not in ("built_facility", "gather"):
                    actions.interact_spam(taps=5, interval=0.18)
                    rewards.dismiss_reward(clicks=2)
                    stats["looted"] += 1
                    marker_stall_count = 0
                    prev_target_xy = None
                    entry["action"] = f"loot_{cat}"
                    entry["prompt"] = f_info.get("primary")
                    log.append(entry)
                    continue

            # Trigger Tab sonar scan on a ~5s cooldown (sonar lasts ~7s in-game)
            now_ts = time.monotonic()
            if (now_ts - last_tab_ts) >= 5.0:
                ctl.tap("tab", hold=0.05, after=0.55)
                last_tab_ts = time.monotonic()
                stats["scans"] += 1
                img = capture_client(gw=gw)
            # Use slightly relaxed template threshold when CloudShell captures below 1080p (upscale softens edges)
            match_th = 0.80 if img.size[0] < 1600 else 0.85
            raw_markers = list(ocr_tpl.detect_floating_markers(img, kinds=kinds, use_ocr=False, threshold=match_th))
            markers = [
                m
                for m in raw_markers
                if not (860.0 <= float(m["x"]) <= 1060.0 and 700.0 <= float(m["y"]) <= 980.0)
            ]
            if not markers:
                no_marker_turns += 1
                prev_target_xy = None
                marker_stall_count = 0
                if no_marker_turns >= 4:
                    stop_reason = "no_markers"
                    entry["action"] = "no_markers_stop"
                    log.append(entry)
                    break
                # Pan 90 deg right to look for more Tab-scanned chests/Wumi
                actions.turn_camera(570, 0, steps=16)
                entry["action"] = "pan_search"
                log.append(entry)
                continue

            no_marker_turns = 0
            markers.sort(key=lambda m: abs(float(m.get("err_x", 0.0))))
            target = markers[0]
            tx, ty = float(target["x"]), float(target["y"])
            err_x = float(target.get("err_x", 0.0))
            # Keep near-1:1 steering on 720p CloudShell so far-side markers snap to center in 1-2 steps
            steer_scale = 0.95 if img.size[0] < 1600 else 1.0
            raw_steer = int(round(int(target.get("steer_dx", 0)) * steer_scale))
            steer_dx = int(max(-max_turn_dx, min(max_turn_dx, raw_steer)))
            if abs(steer_dx) > 20:
                actions.turn_camera(steer_dx, 0, steps=max(8, abs(steer_dx) // 24))

            xy_stalled = (
                prev_target_xy is not None
                and abs(tx - prev_target_xy[0]) <= 8.0
                and abs(ty - prev_target_xy[1]) <= 8.0
            )
            minimap_stalled = (
                prev_chase_img is not None
                and vision.frame_diff(prev_chase_img, img, roi=vision.MINIMAP_DIFF_ROI) < 3.0
            )

            if ty > 800.0:
                # Marker pinned along bottom edge is behind the camera: turn ~180 deg in place instead of walking away
                actions.turn_camera(900, 0, steps=20)
                entry["action"] = "turn_around_to_marker"
                marker_stall_count = 0
            elif abs(err_x) > 360.0:
                # Marker is far to the side/behind: turn in place first instead of orbiting it in circles
                entry["action"] = "turn_to_marker"
                marker_stall_count = 0
            elif xy_stalled or minimap_stalled:
                marker_stall_count += 1
                if marker_stall_count >= 3:
                    # Target is behind a wall/locked chest/unreachable: stop cleanly instead of looping
                    stop_reason = "marker_stalled"
                    entry["action"] = "marker_stalled_stop"
                    entry["target"] = {"kind": target["kind"], "x": tx, "y": ty, "steer_dx": steer_dx}
                    log.append(entry)
                    break
                if ty < 340.0:
                    # Elevated target on a cliff/ledge/roof: step back from rock face before mounting,
                    # then climb with W+Space and land cleanly on top.
                    from . import nav

                    ctl.hold_keys(["s"], duration=0.65)
                    ctl.tap("t", hold=0.06, after=0.45)
                    ctl.hold_keys(["w", "space"], duration=3.0)
                    ctl.hold_keys(["w"], duration=1.2)
                    nav.safe_land(max_sec=6.0, dismount=True)
                    stats["climbs"] += 1
                    entry["action"] = "climb_to_marker"
                else:
                    # Low curb/boulder obstacle: brief mount-hop over it or strafe-jump around
                    if marker_stall_count == 1:
                        ctl.tap("t", hold=0.06, after=0.45)
                        ctl.hold_keys(["w", "space"], duration=1.2)
                        ctl.tap("t", hold=0.06, after=0.6)
                    else:
                        side_key = "a" if (stats["unstucks"] % 2 == 0) else "d"
                        actions.walk(f"w{side_key}", duration=1.0, sprint=True, jump=True, spam_f=True)
                    stats["unstucks"] += 1
                    entry["action"] = "unstuck_hop"
            else:
                marker_stall_count = 0
                actions.walk("w", duration=2.0, sprint=True, jump=False, spam_f=True)
                entry["action"] = "chase_marker"

            prev_chase_img = img
            prev_target_xy = (tx, ty)
            entry["target"] = {"kind": target["kind"], "x": tx, "y": ty, "steer_dx": steer_dx}
            if snap_dir:
                capture_client(gw=gw).save(os.path.join(snap_dir, f"tab_{step_idx:02d}.png"))
            log.append(entry)
    finally:
        ctl.release_movement_keys()

    return {
        "ok": stop_reason in ("completed", "no_markers"),
        "stop_reason": stop_reason,
        "steps_run": len(log),
        "stats": stats,
        "log": log,
    }


DEFAULT_SWEEP_BEARINGS: tuple[float, ...] = (0.0, 75.0, 150.0, 225.0, 300.0, 35.0, 115.0, 195.0, 275.0)


def sweep_area(
    hops: int = 4,
    hop_sec: float = 4.5,
    climb_sec: float = 2.8,
    bearings: Optional[List[float]] = None,
    tab_steps: int = 8,
    poi_steps: int = 6,
    kinds: tuple[str, ...] = ("chest", "wumi", "challenge"),
    max_dist: float = 74.0,
) -> Dict[str, object]:
    """Multi-hop aerial grid sweeper: hops across a subregion, running Tab-sonar loot + minimap POI hunt at each stop.

    Strictly avoids Kibo capture (never touches G).
    """
    from . import nav

    plan = list(bearings) if bearings else list(DEFAULT_SWEEP_BEARINGS)
    totals = {
        "hops_done": 0,
        "looted": 0,
        "puzzles_solved": 0,
        "facilities_built": 0,
        "combats_won": 0,
    }
    hop_logs: List[Dict[str, object]] = []
    stop_reason = "completed"
    gw = focus_game()

    for hop_idx in range(0, max(0, int(hops)) + 1):
        hop_entry: Dict[str, object] = {"hop": hop_idx}
        if hop_idx > 0:
            deg = float(plan[(hop_idx - 1) % len(plan)])
            fly_res = nav.fly_to_bearing(target_bearing=deg, fly_sec=hop_sec, climb_sec=climb_sec, land=True)
            hop_entry["bearing"] = deg
            hop_entry["fly_ok"] = bool(fly_res.get("ok"))
            if fly_res.get("aborted_hazard"):
                hop_entry["aborted"] = "hazard_vignette"
                hop_logs.append(hop_entry)
                stop_reason = "hazard_vignette"
                break

        img = capture_client(gw=gw)
        hud = vision.check_hud_state(img)
        if hud.get("hazard_vignette"):
            hop_entry["aborted"] = "hazard_vignette"
            hop_logs.append(hop_entry)
            stop_reason = "hazard_vignette"
            break
        if not hud["in_world_hud"]:
            rewards.dismiss_reward(clicks=2)
            hud = vision.check_hud_state(capture_client(gw=gw))
            if not hud["in_world_hud"]:
                hop_entry["aborted"] = "not_in_world"
                hop_logs.append(hop_entry)
                stop_reason = "not_in_world"
                break

        tab_res = tab_loot_loop(steps=tab_steps, kinds=kinds)
        t_stats = dict(tab_res.get("stats") or {})
        totals["looted"] += int(t_stats.get("looted", 0))
        totals["puzzles_solved"] += int(t_stats.get("puzzles", 0))
        totals["combats_won"] += int(t_stats.get("combats", 0))
        hop_entry["tab"] = {"stop_reason": tab_res.get("stop_reason"), "stats": t_stats}

        poi_res = hunt_pois(steps=poi_steps, max_dist=max_dist, allow_fly=True)
        p_stats = dict(poi_res.get("stats") or {})
        totals["looted"] += int(p_stats.get("interacts_looted", 0))
        totals["puzzles_solved"] += int(p_stats.get("puzzles_solved", 0))
        totals["facilities_built"] += int(p_stats.get("facilities_built", 0))
        totals["combats_won"] += int(p_stats.get("combats_won", 0))
        hop_entry["poi"] = {"stop_reason": poi_res.get("stop_reason"), "stats": p_stats}

        totals["hops_done"] += 1
        hop_logs.append(hop_entry)
        if tab_res.get("stop_reason") == "hazard_vignette" or poi_res.get("stop_reason") == "hazard_vignette":
            stop_reason = "hazard_vignette"
            break

    return {
        "ok": stop_reason == "completed",
        "stop_reason": stop_reason,
        "totals": totals,
        "hops": hop_logs,
    }


__all__ = ["DEFAULT_SWEEP_BEARINGS", "hunt_pois", "sweep_area", "tab_loot_loop", "tab_scan_markers"]
