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
        }
    )
    stalled_streak: int = 0
    last_bearing: Optional[float] = None
    last_dist: Optional[float] = None
    skip_f_once: bool = False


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

    # Fast path: single Q solves auto-matched glowing puzzles in ~2.8s
    ctl.tap("q", hold=0.06, after=2.8)
    hud_q = vision.check_hud_state(capture_client(gw=gw))
    if hud_q["in_world_hud"] and hud_q["near_kibo_puzzle"]:
        puz_res = nav.solve_puzzle_auto(elements=("fire", "grass", "light", "water", "earth", "ice", "thunder"))
        solved = bool(puz_res.get("ok"))
    else:
        puz_res = {"ok": True, "solved_by": "quick_q"}
        solved = True
    actions.interact_spam(taps=6, interval=0.18)
    rewards.dismiss_reward(clicks=2)
    if solved:
        state.stats["puzzles_solved"] += 1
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
    if cat == "built_facility":
        # Already-built Booster Facility or teardown prompt: do not re-open modal, walk to next POI instead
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

    pois = [p for p in minimap.detect_minimap_pois(img) if (not p["completed"]) and float(p["dist_px"]) <= max_dist]
    if not pois:
        return "no_more_pois"

    target = pois[0]
    bearing = float(target["bearing_deg"])
    dist_px = float(target["dist_px"])
    entry["target_poi"] = target

    same_dir = state.last_bearing is not None and abs(((bearing - state.last_bearing + 180.0) % 360.0) - 180.0) < 35.0
    if same_dir and state.last_dist is not None and (state.last_dist - dist_px) < 6.0:
        state.stalled_streak += 1
    elif not same_dir:
        state.stalled_streak = 0

    if state.stalled_streak >= 3:
        entry["action"] = "skip_unreachable_poi"
        return "poi_unreachable"

    if state.stalled_streak >= 1 and allow_fly and dist_px >= 28.0:
        # Escalate over cliff/rock obstruction via step-back + W+Space 3D flight (skip if already right next to POI)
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

            if hud["in_combat"]:
                _handle_combat_step(gw, state, entry, _should_abort, snap_dir, step_idx)
                log.append(entry)
                continue

            if hud["near_kibo_puzzle"]:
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


__all__ = ["hunt_pois"]
