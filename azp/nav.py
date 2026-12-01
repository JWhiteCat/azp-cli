"""Navigation facade: heading-aligned ground approach, puzzle solving, flight, and POI hunting.

Pure minimap perception is delegated to :mod:`azp.minimap`, 3D flight to :mod:`azp.flight`,
and closed-loop POI hunting to :mod:`azp.poi_hunter`. All public symbols and geometry constants
are re-exported here for backwards compatibility.
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional, Sequence

from . import actions
from . import backend
from . import input_ctl as ctl
from . import vision
from .flight import fly_to_bearing, safe_land
from .minimap import (
    MM_CX,
    MM_CY,
    MM_R,
    detect_minimap_pois,
    estimate_player_heading,
)
from .poi_hunter import hunt_pois, tab_loot_loop, tab_scan_markers
from .win import capture_client, focus_game


def solve_puzzle_auto(
    elements: Optional[Sequence[str]] = None,
    wait_after: float = 2.6,
    require_glow: bool = True,
) -> Dict[str, object]:
    """Try Kibo puzzle wheel slots sequentially until the Q puzzle glow disappears (solved).

    When ``elements`` is ``None`` (default), sweeps all 9 positions of the 3x3 diamond grid
    (``actions.KIBO_WHEEL_GRID_SLOTS``) so custom user ``编辑网格`` layouts work out of the box.
    Verifies ``near_kibo_puzzle`` is active before casting (when ``require_glow=True``) so calling
    ``solve-puzzle`` out of range does not falsely report ``solved_by: "top"``.
    Also verifies the wheel actually opened (aborts cleanly if swimming/blocked) and guards against
    empty wheel slots (presses Esc if clicking a slot leaves ``in_world_hud == False``).
    """
    gw = focus_game()
    tried: List[str] = []
    skipped_empty: List[str] = []
    solved_by: Optional[str] = None

    if require_glow:
        hud0 = vision.check_hud_state(capture_client(gw=gw))
        if not hud0["near_kibo_puzzle"]:
            return {
                "ok": False,
                "solved_by": None,
                "not_near_puzzle": True,
                "tried": tried,
                "skipped_empty": skipped_empty,
            }

    if elements:
        targets = [(el, actions.KIBO_WHEEL_SLOTS[el.lower().strip()]) for el in elements]
    else:
        targets = list(actions.KIBO_WHEEL_GRID_SLOTS)

    for label, xy in targets:
        cast_res = actions.kibo_puzzle_slot(xy, wait_after=wait_after, label=label)
        if not cast_res.get("wheel_opened", True):
            return {
                "ok": False,
                "solved_by": None,
                "wheel_unavailable": True,
                "tried": tried,
                "skipped_empty": skipped_empty,
            }
        tried.append(label)
        img = capture_client(gw=gw)
        hud = vision.check_hud_state(img)
        if not hud["in_world_hud"] and not hud["loading"]:
            # Clicked an empty slot on the wheel; close wheel and keep trying
            ctl.tap("esc", hold=0.06, after=0.35)
            skipped_empty.append(label)
            continue
        if not hud["near_kibo_puzzle"]:
            # Wait briefly and re-verify so temporary skill-cooldown dimming is not mistaken for a solve
            time.sleep(1.1)
            hud2 = vision.check_hud_state(capture_client(gw=gw))
            if hud2["in_world_hud"] and not hud2["near_kibo_puzzle"]:
                solved_by = label
                break

    # Loot any spawned rewards/drops
    actions.interact_spam(taps=4, interval=0.2)
    return {"ok": solved_by is not None, "solved_by": solved_by, "tried": tried, "skipped_empty": skipped_empty}


def approach_poi(
    target_bearing: float,
    walk_sec: float = 2.4,
    sprint: bool = True,
    px_per_deg: float = 6.35,
    spam_f: bool = True,
    unstuck: bool = True,
    abort_fn=None,
) -> Dict[str, object]:
    """Turn toward target_bearing (0=N, 90=E) using current player arrow heading and sprint forward.

    When ``unstuck`` is enabled on runs longer than ~2.5s, monitors minimap frame diff between
    ~2.2s segments and performs an automatic jump + sidestep maneuver if snagged on terrain.
    """
    gw = focus_game()
    if abort_fn is not None and abort_fn():
        return {"aborted": True}
    # Brief tap forward so character/mount arrow aligns with camera even after S/A/D movement
    img_pre = capture_client(gw=gw)
    flying_pre = bool(vision.check_hud_state(img_pre).get("is_flying"))
    ctl.hold_keys(["w"], 0.40 if flying_pre else 0.24)
    time.sleep(0.14)
    if abort_fn is not None and abort_fn():
        return {"aborted": True}
    img = capture_client(gw=gw)
    hud0 = vision.check_hud_state(img)
    flying = bool(hud0.get("is_flying"))
    is_cloud = backend.is_cloud_active()
    heading = estimate_player_heading(img)
    turned_dx = 0
    if heading is not None:
        # Closed-loop yaw alignment: compensates for foot vs mount vs flight camera sensitivity
        # (CloudShell unadjustedMovement raw input matches PC ~5.8-6.35 px/deg).
        # Plus a 180-deg arrow-PCA flip guard on pass 1+ so bright teal/ruin minimaps never reverse direction.
        cur_heading = heading
        max_passes = 3 if flying else 2
        for pass_idx in range(max_passes):
            delta = (target_bearing - cur_heading + 180.0) % 360.0 - 180.0
            tol = 6.0 if pass_idx < max_passes - 1 else 10.0
            if abs(delta) <= tol:
                break
            if flying:
                gain = 5.8 if pass_idx == 0 else 5.5
            else:
                gain = px_per_deg if pass_idx == 0 else 6.0
            step_dx = int(round(delta * gain))
            if abs(step_dx) <= 25:
                break
            # Keep per-step delta <= ~38px so Unity Raw Input never drops large single-frame deltas
            actions.turn_camera(step_dx, 0, steps=max(8, abs(step_dx) // 35), step_delay=0.010)
            turned_dx += step_dx
            expected_h = (cur_heading + (step_dx / gain)) % 360.0
            time.sleep(0.16 if is_cloud else 0.12)
            if pass_idx < max_passes - 1:
                if abort_fn is not None and abort_fn():
                    return {"aborted": True}
                ctl.hold_keys(["w"], 0.50 if flying else (0.34 if is_cloud else 0.22))
                time.sleep(0.20 if is_cloud else 0.12)
                h2 = estimate_player_heading(capture_client(gw=gw))
                if h2 is None:
                    break
                # Guard against occasional 180-deg arrow-PCA flip on bright teal/ruin minimap backgrounds
                err_exp = abs((h2 - expected_h + 180.0) % 360.0 - 180.0)
                if err_exp > 95.0:
                    h2 = (h2 + 180.0) % 360.0
                cur_heading = h2
    if abort_fn is not None and abort_fn():
        return {"aborted": True}

    unstuck_count = 0
    completed = True
    if not unstuck or walk_sec <= 2.6:
        completed = actions.walk("w", duration=walk_sec, sprint=sprint, spam_f=spam_f, abort_fn=abort_fn)
    else:
        remaining = float(walk_sec)
        prev_img = capture_client(gw=gw)
        side_idx = 0
        while remaining > 0.05:
            seg = min(2.2, remaining)
            completed = actions.walk("w", duration=seg, sprint=sprint, spam_f=spam_f, abort_fn=abort_fn)
            remaining -= seg
            if not completed:
                break
            cur_img = capture_client(gw=gw)
            cur_hud = vision.check_hud_state(cur_img)
            if not cur_hud["in_world_hud"]:
                # Opened a repair/build dialog, tutorial, or cutscene — stop immediately
                break
            mm_diff = vision.frame_diff(prev_img, cur_img, roi=vision.MINIMAP_DIFF_ROI)
            prev_img = cur_img
            if mm_diff < 2.8 and remaining > 0.4:
                unstuck_count += 1
                side_key = "d" if (side_idx % 2 == 0) else "a"
                side_idx += 1
                actions.walk(f"w{side_key}", duration=0.85, sprint=sprint, jump=True, spam_f=False, abort_fn=abort_fn)
                prev_img = capture_client(gw=gw)
    img2 = capture_client(gw=gw)
    return {
        "heading_before": heading,
        "target_bearing": target_bearing,
        "turned_dx": turned_dx,
        "unstuck_count": unstuck_count,
        "aborted": not completed,
        "hud_after": vision.check_hud_state(img2),
        "pois_after": detect_minimap_pois(img2),
    }


__all__ = [
    "MM_CX",
    "MM_CY",
    "MM_R",
    "approach_poi",
    "detect_minimap_pois",
    "estimate_player_heading",
    "fly_to_bearing",
    "hunt_pois",
    "safe_land",
    "solve_puzzle_auto",
    "tab_loot_loop",
    "tab_scan_markers",
]
