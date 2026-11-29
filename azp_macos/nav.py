"""Minimap compass heading, POI clustering, bearing navigation, and Kibo puzzle solver."""

from __future__ import annotations

import math
import time
from contextlib import ExitStack
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
from PIL import Image

from ._compat import ndimage

from .bridge import BridgeClient
from .coords import KIBO_WHEEL_SLOTS, CanvasGeometry
from . import input_ctl
from . import vision
from .vision import analyze_frame, geom_from_array, minimap_bounds
from .web_win import capture_canvas_np, capture_canvas_pil, get_user_idle_sec, install_user_activity_tracker

# Empirically calibrated on WellLink Web Cloud Game (+1800px = +165 deg -> ~10.8 px/deg)
DEFAULT_YAW_PX_PER_DEG = 10.8

# Canonical 1920x1080 minimap geometry (also referenced by azp_macos/navmesh.py)
MM_CX = 143
MM_CY = 121
MM_R = 86


def detect_heading(img: np.ndarray, geom: Optional[CanvasGeometry] = None) -> Dict[str, Any]:
    """Estimate player compass heading (0=N, 90=E, 180=S, 270=W) from the minimap.

    Combines two cues inside the minimap circle:
    1. Translucent bright FOV camera cone in annulus r = [12*s, 42*s]
    2. Yellow player arrow tip asymmetry near center r <= 14*s
    """
    g = geom or geom_from_array(img)
    cx, cy, rad = minimap_bounds(g)
    s = g.ui_scale
    h, w = img.shape[:2]

    r_in = max(8, int(round(12 * s)))
    r_out = max(r_in + 10, int(round(44 * s)))

    # Compute luminance in minimap square
    x1, y1 = max(0, cx - r_out), max(0, cy - r_out)
    x2, y2 = min(w, cx + r_out + 1), min(h, cy + r_out + 1)
    patch = img[y1:y2, x1:x2].astype(np.float32)
    if patch.size == 0:
        return {"heading_deg": 0.0, "confidence": 0.0, "method": "fallback"}

    yy, xx = np.mgrid[y1:y2, x1:x2]
    dx = xx - cx
    dy = yy - cy
    dist = np.hypot(dx, dy)
    # Compass bearing: 0=North (-y), 90=East (+x), 180=South (+y), 270=West (-x)
    angles = (np.degrees(np.arctan2(dx, -dy)) + 360.0) % 360.0

    # 1. Translucent FOV cone: neutral-bright lift over dark terrain (exclude red boss / very saturated icons)
    r_ch, g_ch, b_ch = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
    lum = 0.299 * r_ch + 0.587 * g_ch + 0.114 * b_ch
    sat = np.maximum(np.maximum(r_ch, g_ch), b_ch) - np.minimum(np.minimum(r_ch, g_ch), b_ch)
    annulus = (dist >= r_in) & (dist <= r_out) & (sat < 80) & (lum < 210)

    n_bins = 72  # 5-degree bins
    bin_means = np.zeros(n_bins, dtype=np.float32)
    bin_counts = np.zeros(n_bins, dtype=np.int32)
    if annulus.any():
        b_idx = (angles[annulus] / (360.0 / n_bins)).astype(np.int32) % n_bins
        vals = lum[annulus]
        for bi in range(n_bins):
            m = b_idx == bi
            if m.any():
                bin_means[bi] = float(np.median(vals[m]))
                bin_counts[bi] = int(m.sum())

    # Smooth circularly with a ~55-degree boxcar window (11 bins) matching camera FOV cone
    win = 11
    padded = np.concatenate([bin_means[-win:], bin_means, bin_means[:win]])
    kernel = np.ones(win, dtype=np.float32) / win
    smoothed = np.convolve(padded, kernel, mode="same")[win : win + n_bins]

    peak_bin = int(np.argmax(smoothed))
    cone_deg = (peak_bin + 0.5) * (360.0 / n_bins)
    cone_contrast = float(smoothed[peak_bin] - np.median(smoothed))

    # Player body heading is distinct from camera yaw while standing still.
    arrow_deg = estimate_player_heading(img, g)

    # Camera FOV cone directly reflects 3D camera yaw (used by turn/goto-bearing);
    # yellow arrow reflects character body facing (may differ while standing still).
    if cone_contrast >= 4.0:
        heading = cone_deg
        method = "fov_cone"
        conf = min(1.0, cone_contrast / 25.0)
    elif arrow_deg is not None:
        heading = arrow_deg
        method = "arrow_only"
        conf = 0.5
    else:
        heading = cone_deg
        method = "fov_cone_weak"
        conf = 0.2

    return {
        "heading_deg": round(float(heading % 360.0), 1),
        "cone_deg": round(float(cone_deg), 1),
        "character_deg": round(float(arrow_deg), 1) if arrow_deg is not None else None,
        "cone_contrast": round(cone_contrast, 2),
        "confidence": round(conf, 2),
        "method": method,
    }


def estimate_player_heading(img: np.ndarray, geom: Optional[CanvasGeometry] = None) -> Optional[float]:
    """Estimate golden player-arrow direction using PCA and the narrower arrow tip."""
    arr = vision.to_rgb_array(img)
    g = geom or geom_from_array(arr)
    x1, y1, x2, y2 = g.map_box(MM_CX - 11, MM_CY - 11, MM_CX + 11, MM_CY + 11, anchor="tl")
    crop = arr[y1:y2, x1:x2]
    if crop.size == 0:
        return None
    sub = np.asarray(Image.fromarray(crop).resize((22, 22), Image.Resampling.BILINEAR)).astype(np.int16)
    gold = (sub[:, :, 0] > 200) & (sub[:, :, 1] > 160) & (sub[:, :, 2] < 140)
    if g.ui_scale < 0.75 or int(gold.sum()) < 22:
        cloud_gold = (
            (sub[:, :, 0] > 175)
            & (sub[:, :, 1] > 145)
            & (sub[:, :, 2] < 178)
            & ((sub[:, :, 0] - sub[:, :, 2]) > 40)
        )
        if 12 <= int(cloud_gold.sum()) <= 150:
            gold = cloud_gold
    labeled, count = ndimage.label(gold)
    candidates = []
    for label in range(1, count + 1):
        ys, xs = np.where(labeled == label)
        if len(xs) >= 8:
            candidates.append((((xs.mean() - 11) ** 2 + (ys.mean() - 11) ** 2), label))
    if candidates:
        gold = labeled == min(candidates)[1]
    ys, xs = np.where(gold)
    if len(xs) < 12 or len(xs) > 150:
        return None
    points = np.stack([xs, ys], axis=1).astype(np.float64)
    centered = points - points.mean(axis=0)
    _, axes = np.linalg.eigh(np.cov(centered.T))
    major = axes[:, 1]
    along = centered @ major
    across = centered @ axes[:, 0]
    positive, negative = across[along > 0], across[along < 0]
    if len(positive) >= 3 and len(negative) >= 3:
        sign = 1.0 if np.std(positive) < np.std(negative) else -1.0
    else:
        sign = 1.0 if np.mean(along ** 3) >= 0 else -1.0
    tip = major * sign
    return round(math.degrees(math.atan2(float(tip[0]), -float(tip[1]))) % 360.0, 1)


def detect_pois(img: np.ndarray, geom: Optional[CanvasGeometry] = None) -> Dict[str, Any]:
    """Cluster responsive minimap icons, including softened low-resolution cloud video."""
    arr = vision.to_rgb_array(img)
    g = geom or geom_from_array(arr)
    cx, cy, radius = minimap_bounds(g)
    scale = g.ui_scale
    height, width = arr.shape[:2]
    x1, y1 = max(0, cx - radius), max(0, cy - radius)
    x2, y2 = min(width, cx + radius + 1), min(height, cy + radius + 1)
    patch = arr[y1:y2, x1:x2].astype(np.int16)
    heading_info = detect_heading(arr, g)
    if patch.size == 0:
        return {"heading": heading_info, "pois": []}
    yy, xx = np.mgrid[y1:y2, x1:x2]
    distances = np.hypot(xx - cx, yy - cy)
    ring = (distances >= 17 * scale) & (distances <= radius - 9 * scale)
    threshold = 192 if scale < 0.75 else 210
    saturation = patch.max(axis=2) - patch.min(axis=2)
    white = ring & (patch.min(axis=2) > threshold) & (saturation < 42)
    merged = ndimage.binary_dilation(white, iterations=max(1, int(round(2 * scale))))
    labels, count = ndimage.label(merged)
    min_pixels = max(4, int(round((10 if scale < 0.75 else 14) * scale * scale)))
    pois: List[Dict[str, Any]] = []
    for label in range(1, count + 1):
        component = (labels == label) & white
        pixels = int(component.sum())
        if pixels < min_pixels:
            continue
        py, px = np.where(component)
        mean_x, mean_y = float(px.mean() + x1), float(py.mean() + y1)
        dx, dy = mean_x - cx, mean_y - cy
        distance = math.hypot(dx, dy)
        check = arr[
            int(mean_y):min(height, int(mean_y + 16 * scale)),
            int(mean_x):min(width, int(mean_x + 16 * scale)),
        ].astype(np.int16)
        green_pixels = int(((check[:, :, 1] > 165) & (check[:, :, 1] - check[:, :, 0] > 45) & (check[:, :, 2] < 160)).sum())
        pois.append({
            "bearing_deg": round(math.degrees(math.atan2(dx, -dy)) % 360.0, 1),
            "dist_px": round(distance / max(scale, 1e-6), 1),
            "dist_norm": round(distance / max(1, radius), 2),
            "dx": round(dx / max(scale, 1e-6), 1),
            "dy": round(dy / max(scale, 1e-6), 1),
            "x": int(round(mean_x)),
            "y": int(round(mean_y)),
            "pixels": pixels,
            "completed": green_pixels >= max(3, int(round(6 * scale * scale))),
        })
    pois.sort(key=lambda poi: (poi["completed"], poi["dist_px"]))
    return {"heading": heading_info, "pois": pois}


def detect_minimap_pois(img: np.ndarray, geom: Optional[CanvasGeometry] = None) -> List[Dict[str, Any]]:
    """Return POI clusters using the upstream public API."""
    return detect_pois(img, geom)["pois"]


def shortest_angle_delta(current_deg: float, target_deg: float) -> float:
    """Return signed turn angle in (-180, 180] (+ means turn clockwise/right)."""
    return ((target_deg - current_deg + 180.0) % 360.0) - 180.0


def action_stop_reason(result: Dict[str, Any], fallback: str = "action_failed") -> Optional[str]:
    """Read the failure reported by a navigation or gameplay action."""
    if result.get("aborted"):
        return str(result.get("stop_reason") or "user_takeover")
    if result.get("aborted_hazard"):
        return "hazard_vignette"
    if result.get("error"):
        return str(result["error"])
    if result.get("interrupted"):
        return "non_world_hud"
    hud = result.get("hud_after") or result.get("hud") or {}
    if hud.get("hazard_vignette"):
        return "hazard_vignette"
    if hud.get("in_world_hud") is False:
        return "non_world_hud"
    if result.get("ok") is False:
        landing = result.get("landed") or {}
        return str(result.get("stop_reason") or landing.get("error") or fallback)
    return None


def _hold_keys(client: BridgeClient, keys: Sequence[str], sec: float, abort_fn=None) -> bool:
    """Hold keys with bounded cancellation checks and release every pressed key."""
    with ExitStack() as cleanup:
        if abort_fn is not None and abort_fn():
            return False
        if sec <= 0:
            return True
        for key in keys:
            input_ctl.key_down(client, key)
            cleanup.callback(input_ctl.key_up, client, key)
        deadline = time.monotonic() + max(0.0, sec)
        while time.monotonic() < deadline:
            if abort_fn is not None and abort_fn():
                return False
            time.sleep(min(0.03, max(0.0, deadline - time.monotonic())))
        return True


def approach_poi(
    client: BridgeClient,
    target_bearing: float,
    walk_sec: float = 2.4,
    sprint: bool = True,
    px_per_deg: float = DEFAULT_YAW_PX_PER_DEG,
    spam_f: bool = True,
    unstuck: bool = True,
    abort_fn=None,
    align_movement: bool = True,
) -> Dict[str, Any]:
    """Align compass heading and approach a POI with closed-loop yaw and stuck recovery."""
    from . import actions

    if abort_fn is not None and abort_fn():
        return {"aborted": True}
    first, first_geom = capture_canvas_np(client)
    initial_hud = analyze_frame(first, first_geom)
    failure = action_stop_reason({"hud_after": initial_hud})
    if failure is not None:
        return {"ok": False, "stop_reason": failure, "hud_after": initial_hud}
    flying = bool(initial_hud.get("is_flying"))
    if align_movement:
        if not _hold_keys(client, ["w"], 0.40 if flying else 0.24, abort_fn):
            return {"aborted": True}
        time.sleep(0.14)
    frame, geom = capture_canvas_np(client)
    heading = estimate_player_heading(frame, geom) if align_movement else float(detect_heading(frame, geom)["heading_deg"])
    if heading is None:
        info = detect_heading(frame, geom)
        heading = float(info["heading_deg"]) if info["confidence"] > 0.2 else None
    current_heading = heading
    turned_dx = 0.0
    for pass_idx in range(3 if flying else 2):
        if current_heading is None:
            break
        delta = shortest_angle_delta(current_heading, target_bearing)
        if abs(delta) <= (6.0 if pass_idx == 0 else 10.0):
            break
        if abort_fn is not None and abort_fn():
            return {"aborted": True}
        step_dx = delta * px_per_deg
        input_ctl.turn(client, step_dx, 0.0, step_ms=10)
        turned_dx += step_dx
        expected_heading = (current_heading + delta) % 360.0
        time.sleep(0.16)
        if align_movement:
            if not _hold_keys(client, ["w"], 0.50 if flying else 0.34, abort_fn):
                return {"aborted": True}
            time.sleep(0.15)
        next_frame, next_geom = capture_canvas_np(client)
        current_heading = estimate_player_heading(next_frame, next_geom) if align_movement else float(detect_heading(next_frame, next_geom)["heading_deg"])
        if align_movement and current_heading is not None and abs(shortest_angle_delta(expected_heading, current_heading)) > 95.0:
            current_heading = (current_heading + 180.0) % 360.0

    remaining = max(0.0, float(walk_sec))
    unstuck_count = 0
    completed = True
    previous, _ = capture_canvas_np(client)
    while remaining > 0.05:
        duration = min(2.2, remaining) if unstuck else remaining
        result = actions.move(client, "w", sec=duration, sprint=sprint, spam_f=spam_f, abort_fn=abort_fn)
        remaining -= duration
        completed = not result["aborted"]
        if not completed:
            break
        current, current_geom = capture_canvas_np(client)
        current_hud = analyze_frame(current, current_geom)
        failure = action_stop_reason({"hud_after": current_hud})
        if failure is not None:
            return {"ok": False, "stop_reason": failure, "hud_after": current_hud}
        if unstuck and vision.minimap_diff(previous, current) < 2.8 and remaining > 0.4:
            side = "d" if unstuck_count % 2 == 0 else "a"
            unstuck_count += 1
            result = actions.move(client, "w" + side, sec=0.85, sprint=sprint, jump=True, abort_fn=abort_fn)
            if result["aborted"]:
                completed = False
                break
            current, _ = capture_canvas_np(client)
        previous = current
    final, final_geom = capture_canvas_np(client)
    final_heading = detect_heading(final, final_geom)
    return {
        "heading_before": heading,
        "heading_after": final_heading["heading_deg"],
        "target_bearing": target_bearing,
        "turned_dx": round(turned_dx, 1),
        "unstuck_count": unstuck_count,
        "aborted": not completed,
        "hud_after": analyze_frame(final, final_geom),
        "pois_after": detect_minimap_pois(final, final_geom),
    }


def goto_bearing(
    client: BridgeClient,
    target_deg: float,
    sec: float = 2.4,
    sprint: bool = True,
    spam_f: bool = True,
    yaw_px_per_deg: float = DEFAULT_YAW_PX_PER_DEG,
    abort_fn=None,
) -> Dict[str, Any]:
    """Turn toward a compass bearing using the calibrated web-cloud yaw scale."""
    result = approach_poi(client, target_deg, sec, sprint, yaw_px_per_deg, spam_f, abort_fn=abort_fn, align_movement=sec > 0)
    heading = result.get("heading_before")
    result.update({
        "target_deg": target_deg,
        "start_heading": heading,
        "end_heading": result.get("heading_after"),
        "turn_delta_deg": round(shortest_angle_delta(float(heading), target_deg), 1) if heading is not None else None,
        "turn_dx": result.get("turned_dx", 0.0),
        "moved_sec": sec,
    })
    return result


def solve_puzzle(
    client: BridgeClient,
    elements: Optional[List[str]] = None,
    wait: float = 2.6,
    abort_fn=None,
) -> Dict[str, Any]:
    """Try Kibo wheel elements and verify the puzzle glow remains cleared after cooldown."""
    from . import actions

    order = elements if elements is not None else ["light", "grass", "fire", "water", "earth", "ice", "thunder"]
    tried: List[str] = []
    skipped_empty: List[str] = []
    solved_by = None
    aborted = False
    for element in order:
        if abort_fn is not None and abort_fn():
            aborted = True
            break
        if element not in KIBO_WHEEL_SLOTS:
            continue
        result = actions.kibo_puzzle(client, element, wait=wait, abort_fn=abort_fn)
        if result.get("aborted") or (abort_fn is not None and abort_fn()):
            aborted = True
            break
        tried.append(element)
        frame, geom = capture_canvas_np(client)
        hud = analyze_frame(frame, geom)
        if abort_fn is not None and abort_fn():
            aborted = True
            break
        if not hud["in_world_hud"] and not hud["loading"]:
            input_ctl.press_key(client, "esc", hold=0.05)
            time.sleep(0.35)
            skipped_empty.append(element)
            continue
        if hud["in_world_hud"] and not hud["near_kibo_puzzle"]:
            time.sleep(1.1)
            frame, geom = capture_canvas_np(client)
            verified = analyze_frame(frame, geom)
            if verified["in_world_hud"] and not verified["near_kibo_puzzle"]:
                solved_by = element
                break
    if not aborted:
        loot = actions.interact(client, taps=4, interval=0.2, abort_fn=abort_fn)
        aborted = bool(loot.get("aborted"))
    return {"ok": solved_by is not None and not aborted, "solved": solved_by is not None, "solved_by": solved_by, "tried": tried, "skipped_empty": skipped_empty, "aborted": aborted}


def solve_puzzle_auto(
    client: BridgeClient,
    elements: Sequence[str] = ("grass", "fire", "light", "water", "thunder", "ice", "earth"),
    wait_after: float = 2.6,
    abort_fn=None,
) -> Dict[str, Any]:
    return solve_puzzle(client, list(elements), wait=wait_after, abort_fn=abort_fn)


def safe_land(client: BridgeClient, max_sec: float = 6.5, dismount: bool = True, abort_fn=None) -> Dict[str, Any]:
    """Descend with Ctrl and dismount after the view settles at touchdown."""
    frame, geom = capture_canvas_np(client)
    hud = analyze_frame(frame, geom)
    if not hud.get("is_flying"):
        return {"ok": True, "was_flying": False, "descend_sec": 0.0, "hud": hud}
    started = time.monotonic()
    previous = frame
    settled_streak = 0
    touchdown = False
    while time.monotonic() - started < max_sec:
        if not _hold_keys(client, ["ctrl"], min(0.65, max_sec - (time.monotonic() - started)), abort_fn):
            return {"ok": False, "aborted": True, "descend_sec": round(time.monotonic() - started, 2)}
        frame, geom = capture_canvas_np(client)
        hud = analyze_frame(frame, geom)
        if not hud.get("is_flying"):
            touchdown = True
            break
        diff = vision.frame_diff(previous, frame, roi=(280, 560, 1640, 920))
        previous = frame
        settled_streak = settled_streak + 1 if diff < 3.0 else 0
        if settled_streak >= 2:
            touchdown = True
            break
    if touchdown and dismount and hud.get("is_flying"):
        input_ctl.press_key(client, "t", hold=0.06)
        time.sleep(0.95)
        frame, geom = capture_canvas_np(client)
        hud = analyze_frame(frame, geom)
    return {
        "ok": touchdown,
        "was_flying": True,
        "descend_sec": round(time.monotonic() - started, 2),
        "dismounted": not hud.get("is_flying", False),
        "error": None if touchdown else "touchdown_timeout",
        "hud": hud,
    }


def fly_to_bearing(
    client: BridgeClient,
    target_bearing: float,
    fly_sec: float = 2.4,
    climb_sec: float = 2.5,
    boost: bool = True,
    land: bool = False,
    abort_fn=None,
) -> Dict[str, Any]:
    """Summon the default flying mount, verify takeoff, align compass and cruise."""
    from . import actions

    if abort_fn is not None and abort_fn():
        return {"ok": False, "aborted": True}
    frame, geom = capture_canvas_np(client)
    initial_hud = analyze_frame(frame, geom)
    failure = action_stop_reason({"hud_after": initial_hud})
    if failure is not None:
        return {"ok": False, "stop_reason": failure, "hud_after": initial_hud}
    took_off = not initial_hud.get("is_flying")
    if took_off:
        actions.mount(client)
        frame, geom = capture_canvas_np(client)
        mounted_hud = analyze_frame(frame, geom)
        failure = action_stop_reason({"hud_after": mounted_hud})
        if failure is not None:
            return {"ok": False, "stop_reason": failure, "hud_after": mounted_hud}
        if not mounted_hud.get("is_flying"):
            if not _hold_keys(client, ["s"], 0.65, abort_fn):
                return {"ok": False, "aborted": True}
            actions.mount(client)
            frame, geom = capture_canvas_np(client)
            hud = analyze_frame(frame, geom)
            failure = action_stop_reason({"hud_after": hud})
            if failure is not None:
                return {"ok": False, "stop_reason": failure, "hud_after": hud}
            if not hud.get("is_flying"):
                return {"ok": False, "error": "takeoff_failed", "took_off": False, "hud_after": hud}
    alignment = approach_poi(client, target_bearing, walk_sec=0.25, sprint=False, spam_f=False, unstuck=False, abort_fn=abort_fn)
    if alignment.get("aborted"):
        return {"ok": False, "aborted": True, "align": alignment}
    vertical_sec = min(1.0, max(0.0, climb_sec) * 0.35)
    forward_sec = max(0.0, climb_sec - vertical_sec)
    if not _hold_keys(client, ["space"], vertical_sec, abort_fn) or not _hold_keys(client, ["w", "space"], forward_sec, abort_fn):
        return {"ok": False, "aborted": True, "align": alignment}
    remaining = max(0.0, fly_sec)
    previous, geom = capture_canvas_np(client)
    hp_start = float(analyze_frame(previous, geom).get("hp_bar_ratio", 0.0))
    climbs_unstuck = 0
    aborted = False
    hazard = False
    interrupted = False
    while remaining > 0.05:
        duration = min(1.8, remaining)
        if not _hold_keys(client, ["w", "shift"] if boost else ["w"], duration, abort_fn):
            aborted = True
            break
        remaining -= duration
        frame, geom = capture_canvas_np(client)
        hud = analyze_frame(frame, geom)
        if not hud["in_world_hud"]:
            interrupted = True
            break
        hp_current = float(hud.get("hp_bar_ratio", 0.0))
        if hud.get("hazard_vignette") or (hp_start > 0.25 and hp_start - hp_current > 0.16 and not hud.get("in_combat")):
            hazard = True
            break
        if vision.minimap_diff(previous, frame) < 2.5 and remaining > 0.25:
            climbs_unstuck += 1
            if not _hold_keys(client, ["space"], 1.4, abort_fn) or not _hold_keys(client, ["w", "space"], 1.8, abort_fn):
                aborted = True
                break
            frame, _ = capture_canvas_np(client)
        previous = frame
    landing = safe_land(client, dismount=True, abort_fn=abort_fn) if land and not (aborted or hazard or interrupted) else None
    if landing is not None and landing.get("aborted"):
        aborted = True
    frame, geom = capture_canvas_np(client)
    return {
        "ok": not (aborted or hazard or interrupted) and (landing is None or bool(landing.get("ok"))),
        "aborted": aborted,
        "aborted_hazard": hazard,
        "interrupted": interrupted,
        "took_off": took_off,
        "target_bearing": target_bearing,
        "heading_before": alignment.get("heading_before"),
        "turned_dx": alignment.get("turned_dx"),
        "climbs_unstuck": climbs_unstuck,
        "landed": landing,
        "hud_after": analyze_frame(frame, geom),
        "pois_after": detect_minimap_pois(frame, geom),
    }


def hunt_pois(
    client: BridgeClient,
    steps: int = 12,
    max_dist: float = 72.0,
    allow_fly: bool = True,
    idle_sec: float = 0.0,
    snap_dir: Optional[str] = None,
) -> Dict[str, object]:
    """Autonomous closed-loop minimap POI hunter: approach, cliff-climb via flight, solve puzzles, build facilities, fight & loot.

    With ``idle_sec > 0``, waits for the browser activity tracker and yields when the user resumes input.
    """
    import os

    from . import actions, ocr_tpl

    if snap_dir:
        os.makedirs(snap_dir, exist_ok=True)

    if idle_sec > 0:
        install_user_activity_tracker(client)

    def _should_abort() -> bool:
        return idle_sec > 0 and get_user_idle_sec(client) < 0.8

    log: List[Dict[str, object]] = []
    stats = {
        "puzzles_solved": 0,
        "facilities_built": 0,
        "interacts_looted": 0,
        "combats_won": 0,
        "flight_climbs": 0,
        "recoveries": 0,
    }
    stalled_streak = 0
    last_bearing: Optional[float] = None
    last_dist: Optional[float] = None
    skip_f_once = False
    stop_reason = "completed"

    if idle_sec > 0:
        t_wait = time.time()
        while get_user_idle_sec(client) < idle_sec:
            if time.time() - t_wait > max(30.0, idle_sec * 3.0):
                return {"ok": False, "stop_reason": "user_active_timeout", "steps_run": 0, "stats": stats, "log": log}
            time.sleep(0.5)
    for step_idx in range(1, max(0, steps) + 1):
        if _should_abort():
            stop_reason = "user_takeover"
            break
        img = capture_canvas_pil(client)[0]
        hud = analyze_frame(img)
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
            if not ocr_tpl.is_ocr_available():
                entry.update(action="paused_recovery", error="rapidocr_onnxruntime_required")
                log.append(entry)
                stop_reason = "ocr_required_for_recovery"
                break
            try:
                rec = ocr_tpl.recover_anomaly(client, auto_confirm_repair=True, abort_fn=_should_abort)
            except (RuntimeError, ImportError, OSError) as exc:
                entry.update(action="paused_recovery", error=str(exc))
                log.append(entry)
                stop_reason = "ocr_unavailable"
                break
            entry["action"] = "recover"
            entry["result"] = rec
            failure = action_stop_reason(rec, "recovery_failed")
            if failure is not None:
                log.append(entry)
                stop_reason = failure
                break
            stats["recoveries"] += 1
            if rec.get("executed") in ("closed_build_panel", "built_and_closed", "cancelled_dialog"):
                skip_f_once = True
            if _should_abort():
                log.append(entry)
                stop_reason = "user_takeover"
                break
            if not analyze_frame(capture_canvas_pil(client)[0])["in_world_hud"]:
                dismissed = actions.dismiss(client, clicks=2, abort_fn=_should_abort)
                failure = action_stop_reason(dismissed)
                if failure is not None or _should_abort():
                    log.append(entry)
                    stop_reason = failure or "user_takeover"
                    break
                input_ctl.press_key(client, "esc", hold=0.06)
                time.sleep(0.5)
            log.append(entry)
            continue
        if hud["in_combat"]:
            res = actions.combat(client, sec=14.0, switch=True, abort_fn=_should_abort)
            entry["action"] = "combat"
            entry["result"] = res
            failure = action_stop_reason(res, "combat_failed")
            if failure is None and _should_abort():
                failure = "user_takeover"
            log.append(entry)
            if failure is not None:
                stop_reason = failure
                break
            stats["combats_won"] += 1
            stalled_streak = 0
            if snap_dir:
                capture_canvas_pil(client)[0].save(os.path.join(snap_dir, f"hunt_{step_idx:02d}_combat.png"))
            continue
        if hud["near_kibo_puzzle"]:
            # Fast path: single Q solves auto-matched glowing puzzles in ~2.8s
            input_ctl.press_key(client, "q", hold=0.06)
            time.sleep(2.8)
            hud_q = analyze_frame(capture_canvas_pil(client)[0])
            if hud_q["in_world_hud"] and hud_q["near_kibo_puzzle"]:
                puz_res = solve_puzzle_auto(client, elements=("fire", "grass", "light", "water", "earth", "ice", "thunder"), abort_fn=_should_abort)
                solved = bool(puz_res.get("ok"))
            else:
                solved = bool(hud_q["in_world_hud"] and not hud_q["near_kibo_puzzle"])
                puz_res = {"ok": solved, "solved_by": "quick_q" if solved else None}
            failure = action_stop_reason(puz_res, "puzzle_failed")
            if failure is None and _should_abort():
                failure = "user_takeover"
            if failure is not None:
                entry.update(action="solve_puzzle", result=puz_res)
                log.append(entry)
                stop_reason = failure
                break
            loot = actions.interact(client, taps=6, interval=0.18, abort_fn=_should_abort)
            failure = action_stop_reason(loot)
            if failure is not None:
                entry.update(action="solve_puzzle", result=loot)
                log.append(entry)
                stop_reason = failure
                break
            dismissed = actions.dismiss(client, clicks=2, abort_fn=_should_abort)
            failure = action_stop_reason(dismissed)
            if failure is not None:
                entry.update(action="solve_puzzle", result=dismissed)
                log.append(entry)
                stop_reason = failure
                break
            if solved:
                stats["puzzles_solved"] += 1
            entry["action"] = "solve_puzzle"
            entry["result"] = puz_res
            log.append(entry)
            stalled_streak = 0
            if snap_dir:
                capture_canvas_pil(client)[0].save(os.path.join(snap_dir, f"hunt_{step_idx:02d}_puzzle.png"))
            continue
        if hud["has_interact_f"] and not skip_f_once:
            if not ocr_tpl.is_ocr_available():
                entry.update(action="paused_interaction", error="rapidocr_onnxruntime_required")
                log.append(entry)
                stop_reason = "ocr_required_for_interaction"
                break
            try:
                f_info = ocr_tpl.read_interact_prompt(img)
            except (RuntimeError, ImportError, OSError) as exc:
                entry.update(action="paused_interaction", error=str(exc))
                log.append(entry)
                stop_reason = "ocr_unavailable"
                break
            cat = str(f_info.get("category", "unknown"))
            if cat == "built_facility":
                # Already-built Booster Facility or teardown prompt: do not re-open modal, walk to next POI instead
                skip_f_once = True
            elif cat == "facility":
                f_res = actions.build_facility(client, abort_fn=_should_abort)
                failure = action_stop_reason(f_res, "build_failed")
                if failure is None and _should_abort():
                    failure = "user_takeover"
                if failure is not None:
                    entry.update(action="build_facility", result=f_res)
                    log.append(entry)
                    stop_reason = failure
                    break
                stats["facilities_built"] += 1
                skip_f_once = True
                entry["action"] = "build_facility"
                entry["result"] = f_res
                log.append(entry)
                stalled_streak = 0
                if snap_dir:
                    capture_canvas_pil(client)[0].save(os.path.join(snap_dir, f"hunt_{step_idx:02d}_{cat}.png"))
                continue
            else:
                loot = actions.interact(client, taps=6, interval=0.18, abort_fn=_should_abort)
                failure = action_stop_reason(loot)
                if failure is not None:
                    entry.update(action=f"interact_{cat}", result=loot)
                    log.append(entry)
                    stop_reason = failure
                    break
                dismissed = actions.dismiss(client, clicks=2, abort_fn=_should_abort)
                failure = action_stop_reason(dismissed)
                if failure is not None:
                    entry.update(action=f"interact_{cat}", result=dismissed)
                    log.append(entry)
                    stop_reason = failure
                    break
                stats["interacts_looted"] += 1
                entry["action"] = f"interact_{cat}"
                entry["prompt"] = f_info.get("primary")
                log.append(entry)
                stalled_streak = 0
                if snap_dir:
                    capture_canvas_pil(client)[0].save(os.path.join(snap_dir, f"hunt_{step_idx:02d}_{cat}.png"))
                continue
        pois = [p for p in detect_minimap_pois(img) if (not p["completed"]) and float(p["dist_px"]) <= max_dist]
        if not pois:
            stop_reason = "no_more_pois"
            break
        target = pois[0]
        bearing = float(target["bearing_deg"])
        dist_px = float(target["dist_px"])
        entry["target_poi"] = target
        same_dir = last_bearing is not None and abs(((bearing - last_bearing + 180.0) % 360.0) - 180.0) < 35.0
        if same_dir and last_dist is not None and (last_dist - dist_px) < 6.0:
            stalled_streak += 1
        elif not same_dir:
            stalled_streak = 0
        if stalled_streak >= 3:
            entry["action"] = "skip_unreachable_poi"
            log.append(entry)
            stop_reason = "poi_unreachable"
            break
        if stalled_streak >= 1 and allow_fly and dist_px >= 28.0:
            # Escalate over cliff/rock obstruction via step-back + W+Space 3D flight (skip if already right next to POI)
            back_deg = (bearing + 180.0) % 360.0
            back_result = approach_poi(client, target_bearing=back_deg, walk_sec=0.85, sprint=False, spam_f=False, unstuck=False, abort_fn=_should_abort)
            failure = action_stop_reason(back_result, "approach_failed")
            if failure is None and _should_abort():
                failure = "user_takeover"
            if failure is not None:
                entry.update(action="step_back", result=back_result)
                log.append(entry)
                stop_reason = failure
                break
            fly_sec = min(2.2, max(0.6, dist_px / 28.0))
            f_res = fly_to_bearing(
                client,
                target_bearing=bearing,
                fly_sec=fly_sec,
                climb_sec=3.8,
                boost=False,
                land=True,
                abort_fn=_should_abort,
            )
            entry["action"] = "fly_climb_poi"
            entry["result"] = f_res
            failure = action_stop_reason(f_res, "flight_failed")
            if failure is None and _should_abort():
                failure = "user_takeover"
            if failure is not None:
                log.append(entry)
                stop_reason = failure
                break
            stats["flight_climbs"] += 1
        else:
            walk_sec = min(3.0, max(0.7, dist_px / 18.0))
            a_res = approach_poi(
                client,
                target_bearing=bearing,
                walk_sec=walk_sec,
                sprint=(dist_px > 26.0),
                spam_f=not skip_f_once,
                unstuck=True,
                abort_fn=_should_abort,
            )
            skip_f_once = False
            entry["action"] = "walk_to_poi"
            entry["unstuck_count"] = a_res.get("unstuck_count", 0)
            failure = action_stop_reason(a_res, "approach_failed")
            if failure is None and _should_abort():
                failure = "user_takeover"
            if failure is not None:
                entry["result"] = a_res
                log.append(entry)
                stop_reason = failure
                break
        last_bearing = bearing
        last_dist = dist_px
        log.append(entry)

    return {
        "ok": stop_reason in ("completed", "no_more_pois"),
        "stop_reason": stop_reason,
        "steps_run": len(log),
        "stats": stats,
        "log": log,
    }
