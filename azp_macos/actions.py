"""High-level exploration, combat, Home Ranch, teleport, reward claiming, and cloud session loops."""

from __future__ import annotations

import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .bridge import BridgeClient
from .coords import JOURNAL_MILESTONE_X, JOURNAL_TABS, KIBO_WHEEL_SLOTS, MOUNT_WHEEL_SLOTS, UI_POINTS
from . import input_ctl
from .nav import DEFAULT_YAW_PX_PER_DEG
from .vision import analyze_frame, is_confirm_dialog, is_home_ranch, minimap_diff
from .web_win import (
    DEFAULT_SNAP_QUALITY,
    DEFAULT_SNAP_SCALE,
    capture_canvas_np,
    capture_canvas_pil,
    get_user_idle_sec,
    get_web_state,
    install_user_activity_tracker,
    is_game_foreground,
    save_snapshot,
)


def move(
    client: BridgeClient,
    direction: str = "w",
    sec: float = 1.5,
    sprint: bool = False,
    jump: bool = False,
    spam_f: bool = False,
    abort_fn=None,
) -> Dict[str, Any]:
    """Move with bounded takeover checks and guaranteed release of held movement keys."""
    keys = list(dict.fromkeys(ch for ch in direction.lower() if ch in ("w", "a", "s", "d"))) or ["w"]
    aborted = False
    with ExitStack() as cleanup:
        if abort_fn is not None and abort_fn():
            aborted = True
        else:
            for key in keys:
                input_ctl.key_down(client, key)
                cleanup.callback(input_ctl.key_up, client, key)
            if sprint:
                time.sleep(0.05)
                input_ctl.press_key(client, "shift", hold=0.06)
                input_ctl.key_down(client, "shift")
                cleanup.callback(input_ctl.key_up, client, "shift")
            deadline = time.monotonic() + max(0.0, sec)
            next_f = time.monotonic() + 0.15
            next_jump = time.monotonic() + 0.35
            while time.monotonic() < deadline:
                if abort_fn is not None and abort_fn():
                    aborted = True
                    break
                now = time.monotonic()
                if spam_f and now >= next_f:
                    input_ctl.press_key(client, "f", hold=0.04)
                    next_f = now + 0.22
                if jump and now >= next_jump:
                    input_ctl.press_key(client, "space", hold=0.06)
                    next_jump = now + 0.9
                time.sleep(min(0.03, max(0.0, deadline - time.monotonic())))
    return {"dir": "".join(keys), "sec": sec, "sprint": sprint, "jump": jump, "spam_f": spam_f, "aborted": aborted, "completed": not aborted}


def mount(client: BridgeClient, select: Optional[str] = None) -> Dict[str, Any]:
    """Toggle Kibo mount (T) or explicitly pick bird/wolf via hold-T mount wheel."""
    if select:
        key = select.strip().lower()
        if key not in MOUNT_WHEEL_SLOTS:
            raise ValueError(f"Unknown mount slot {select!r}. Valid: {sorted(MOUNT_WHEEL_SLOTS)}")
        x, y, anchor = MOUNT_WHEEL_SLOTS[key]
        input_ctl.key_down(client, "t")
        try:
            time.sleep(0.85)
            input_ctl.click(client, x, y, anchor=anchor)
            time.sleep(0.15)
        finally:
            input_ctl.key_up(client, "t")
        time.sleep(0.95)
        return {"action": "mount_select", "mount": key}

    input_ctl.press_key(client, "t", hold=0.06)
    # Mount-up animation locks camera yaw for ~0.9s
    time.sleep(0.95)
    return {"action": "mount_toggle"}


def exit_home_ranch(client: BridgeClient, timeout: float = 25.0, abort_fn=None) -> Dict[str, Any]:
    """Exit 星临者的家园 (Home Ranch) via H -> 确认 (1245, 660) and wait for open-world HUD."""
    img, geom = capture_canvas_np(client)
    st = analyze_frame(img, geom)
    if st["in_world_hud"]:
        return {"ok": True, "already_in_world": True}

    if abort_fn is not None and abort_fn():
        return {"ok": False, "aborted": True}
    if not st["confirm_dialog"]:
        input_ctl.press_key(client, "h", hold=0.06)
        time.sleep(1.0)
        img, geom = capture_canvas_np(client)

    if abort_fn is not None and abort_fn():
        return {"ok": False, "aborted": True}
    if is_confirm_dialog(img, geom):
        cx, cy, ca = UI_POINTS["modal_confirm"]
        input_ctl.click(client, cx, cy, anchor=ca)
    else:
        return {"ok": False, "error": "home_exit_confirm_dialog_not_shown"}

    t0 = time.time()
    while (time.time() - t0) < timeout:
        if abort_fn is not None and abort_fn():
            return {"ok": False, "aborted": True}
        time.sleep(0.8)
        cur, cg = capture_canvas_np(client)
        cst = analyze_frame(cur, cg)
        if cst["in_world_hud"] and not cst["loading"]:
            return {"ok": True, "elapsed_sec": round(time.time() - t0, 1)}
    return {"ok": False, "error": "timeout_waiting_open_world", "elapsed_sec": round(time.time() - t0, 1)}


def home_harvest(client: BridgeClient, return_to_world: bool = True, timeout: float = 25.0) -> Dict[str, Any]:
    """Enter Home Ranch (H), one-click harvest 建筑管理 -> 一键收取 (尘石/矿/木/结晶), and optionally exit."""
    img, geom = capture_canvas_np(client)
    entered = False
    if not is_home_ranch(img, geom):
        input_ctl.press_key(client, "h", hold=0.06)
        time.sleep(1.1)
        chk, cg = capture_canvas_np(client)
        if is_confirm_dialog(chk, cg):
            cx, cy, ca = UI_POINTS["modal_confirm"]
            input_ctl.click(client, cx, cy, anchor=ca)
            entered = True
            t0 = time.time()
            while (time.time() - t0) < timeout:
                time.sleep(0.8)
                cur, curg = capture_canvas_np(client)
                if is_home_ranch(cur, curg):
                    break
        else:
            return {"ok": False, "error": "home_enter_dialog_not_shown"}

    # Open 家园中枢 (G) -> 建筑管理 (180, 730) -> 一键收取 (105, 895)
    input_ctl.press_key(client, "g", hold=0.06)
    time.sleep(1.1)
    bx, by, ba = UI_POINTS["home_building_mgr"]
    input_ctl.click(client, bx, by, anchor=ba)
    time.sleep(1.0)
    hx, hy, ha = UI_POINTS["home_harvest_all"]
    input_ctl.click(client, hx, hy, anchor=ha)
    time.sleep(1.2)
    # Close harvest summary X (1855, 245) & dismiss level-up popup (960, 950)
    clx, cly, cla = UI_POINTS["home_harvest_close"]
    input_ctl.click(client, clx, cly, anchor=cla)
    time.sleep(0.8)
    dx, dy, da = UI_POINTS["dismiss_low"]
    input_ctl.click(client, dx, dy, anchor=da)
    time.sleep(0.6)
    input_ctl.click(client, dx, dy, anchor=da)
    time.sleep(0.5)
    input_ctl.press_key(client, "esc", hold=0.06)
    time.sleep(0.6)
    input_ctl.press_key(client, "esc", hold=0.06)
    time.sleep(0.7)

    exit_res = exit_home_ranch(client, timeout=timeout) if return_to_world else None
    return {
        "ok": True if exit_res is None else bool(exit_res["ok"]),
        "entered_home": entered,
        "returned_to_world": return_to_world,
        "exit": exit_res,
    }


def interact(client: BridgeClient, taps: int = 5, interval: float = 0.18, abort_fn=None) -> Dict[str, Any]:
    completed = 0
    for index in range(max(0, taps)):
        if abort_fn is not None and abort_fn():
            break
        input_ctl.press_key(client, "f", hold=0.05)
        completed += 1
        if index + 1 < taps:
            time.sleep(interval)
    return {"action": "interact", "taps": completed, "aborted": completed < max(0, taps)}


def dismiss(client: BridgeClient, clicks: int = 2, interval: float = 0.35, abort_fn=None) -> Dict[str, Any]:
    x, y, anchor = UI_POINTS["dismiss"]
    completed = 0
    for index in range(max(0, clicks)):
        if abort_fn is not None and abort_fn():
            break
        input_ctl.click(client, x, y, anchor=anchor)
        completed += 1
        if index + 1 < clicks:
            time.sleep(interval)
    return {"action": "dismiss", "clicks": completed, "aborted": completed < max(0, clicks)}


def scan360(
    client: BridgeClient,
    out_dir: str = "snaps/scout",
    prefix: str = "s",
    yaw_px_per_deg: float = DEFAULT_YAW_PX_PER_DEG,
    scale: float = DEFAULT_SNAP_SCALE,
    quality: int = int(DEFAULT_SNAP_QUALITY * 100),
) -> Dict[str, Any]:
    """Capture 4-direction 360-degree panoramic views (compressed in-browser for speed)."""
    labels = ["front", "right", "back", "left"]
    turn90 = 90.0 * yaw_px_per_deg
    saved: List[str] = []
    Path(out_dir).mkdir(parents=True, exist_ok=True)

    for idx, label in enumerate(labels):
        if idx > 0:
            input_ctl.turn(client, turn90, 0.0)
            time.sleep(0.35)
        img, _ = capture_canvas_pil(client, fmt="jpeg", quality=quality / 100.0, scale=scale)
        p = save_snapshot(img, f"{out_dir}/{prefix}_{idx}_{label}.jpg", quality=quality)
        saved.append(str(p))

    input_ctl.turn(client, turn90, 0.0)
    time.sleep(0.25)
    return {"saved": saved, "scale": scale, "quality": quality}


def kibo_puzzle(client: BridgeClient, element: str, wait: float = 2.8, abort_fn=None) -> Dict[str, Any]:
    """Hold Q wheel for 0.85s, release, wait 0.45s, and cast the specified element."""
    elem = element.strip().lower()
    if elem not in KIBO_WHEEL_SLOTS:
        raise ValueError(f"Unknown Kibo element {elem!r}. Valid: {sorted(KIBO_WHEEL_SLOTS)}")
    x, y, anchor = KIBO_WHEEL_SLOTS[elem]
    if abort_fn is not None and abort_fn():
        return {"element": elem, "aborted": True}
    input_ctl.key_down(client, "q")
    try:
        time.sleep(0.85)
    finally:
        input_ctl.key_up(client, "q")
    time.sleep(0.45)
    if abort_fn is not None and abort_fn():
        return {"element": elem, "aborted": True}
    input_ctl.click(client, x, y, anchor=anchor)
    time.sleep(wait)
    img, geom = capture_canvas_np(client)
    st = analyze_frame(img, geom)
    return {"element": elem, "near_kibo_puzzle": st["near_kibo_puzzle"], "in_world_hud": st["in_world_hud"]}


def capture_kibo(client: BridgeClient, throws: int = 1, wait: float = 3.5) -> Dict[str, Any]:
    """Star-Bond Kibo capture: G -> LMB throw -> wait -> G exit."""
    input_ctl.press_key(client, "g", hold=0.06)
    time.sleep(0.55)
    for _ in range(max(1, throws)):
        input_ctl.click(client, 960, 540, anchor="center", button="left")
        time.sleep(wait)
    input_ctl.press_key(client, "g", hold=0.06)
    time.sleep(0.35)
    return {"throws": throws, "wait": wait}


def combat(
    client: BridgeClient,
    sec: float = 6.0,
    switch: bool = True,
    early_exit: bool = True,
    abort_fn=None,
    summon_kibo: bool = True,
) -> Dict[str, Any]:
    """Execute Kibo, attack, skill, dodge and party rotations with takeover checks."""
    started = time.monotonic()
    deadline = started + max(1.0, sec)
    cycle = 0
    char_index = 1
    no_combat_streak = 0
    aborted = bool(abort_fn is not None and abort_fn())
    if summon_kibo and not aborted:
        input_ctl.press_key(client, "z", hold=0.05)
        time.sleep(0.08)
    while not aborted and time.monotonic() < deadline:
        if abort_fn is not None and abort_fn():
            aborted = True
            break
        cycle += 1
        for _ in range(4):
            if abort_fn is not None and abort_fn():
                aborted = True
                break
            input_ctl.click(client, 960, 540, anchor="center", button="left", hold=0.05)
            time.sleep(0.16)
            if time.monotonic() >= deadline:
                break
        if aborted or time.monotonic() >= deadline:
            break
        rotation = [("e", 0.14)]
        if cycle % 2 == 0:
            rotation.append(("q", 0.14))
        if cycle % 3 == 0:
            rotation.append(("r", 0.18))
        if cycle % 2 == 1:
            rotation.append(("shift", 0.10))
        if switch and cycle % 3 == 0:
            char_index = (char_index % 3) + 1
            rotation.extend(((str(char_index), 0.14), ("e", 0.12)))
        for key, delay in rotation:
            if abort_fn is not None and abort_fn():
                aborted = True
                break
            input_ctl.press_key(client, key, hold=0.06)
            time.sleep(delay)
        if aborted:
            break
        if early_exit and cycle >= 2:
            img, geom = capture_canvas_np(client)
            hud = analyze_frame(img, geom)
            no_combat_streak = no_combat_streak + 1 if hud["in_world_hud"] and not hud["in_combat"] else 0
            if no_combat_streak >= 2:
                break
    stop_reason = "user_takeover" if aborted or (abort_fn is not None and abort_fn()) else None
    hud = None
    if stop_reason is None:
        img, geom = capture_canvas_np(client)
        hud = analyze_frame(img, geom)
        if hud.get("hazard_vignette"):
            stop_reason = "hazard_vignette"
        elif not hud["in_world_hud"]:
            stop_reason = "non_world_hud"
        elif hud["in_combat"]:
            stop_reason = "combat_incomplete"
        else:
            loot = interact(client, taps=4, interval=0.18, abort_fn=abort_fn)
            if loot.get("aborted"):
                stop_reason = "user_takeover"
    return {
        "ok": stop_reason is None,
        "cycles": cycle,
        "early_exit": early_exit,
        "elapsed": round(time.monotonic() - started, 2),
        "aborted": stop_reason == "user_takeover",
        "stop_reason": stop_reason or "completed",
        "hud": hud,
    }


def switch_world_zone(client: BridgeClient, zone: str, map_open: bool = False) -> Dict[str, Any]:
    """Open 世界地图 (1810, 950) and enter target region map (charlulu / sprout_valley)."""
    zmap = {
        "charlulu": "zone_charlulu",
        "夏露露村": "zone_charlulu",
        "sprout_valley": "zone_sprout_valley",
        "sprout": "zone_sprout_valley",
        "新芽山谷": "zone_sprout_valley",
    }
    key = zmap.get(zone.strip().lower())
    if not key:
        raise ValueError(f"Unknown world zone {zone!r}. Valid: charlulu, sprout_valley")
    if not map_open:
        input_ctl.press_key(client, "m", hold=0.06)
        time.sleep(0.95)
    wx, wy, wa = UI_POINTS["world_map"]
    input_ctl.click(client, wx, wy, anchor=wa)
    time.sleep(0.9)
    zx, zy, za = UI_POINTS[key]
    input_ctl.click(client, zx, zy, anchor=za)
    time.sleep(1.0)
    return {"ok": True, "zone": key}


def teleport(
    client: BridgeClient,
    x: float,
    y: float,
    map_open: bool = False,
    timeout: float = 18.0,
    raw: bool = False,
    anchor: str = "center",
) -> Dict[str, Any]:
    """Click a map waypoint (auto-dragging above bottom zoom bar if needed) -> 传送 -> wait for HUD."""
    if not map_open:
        input_ctl.press_key(client, "m", hold=0.06)
        time.sleep(0.95)

    # Bottom zoom-bar protection: if canonical y >= 885, drag map upward first so click lands cleanly
    target_y = y
    if (not raw) and y >= 885.0:
        dy = min(280.0, y - 620.0)
        input_ctl.drag(client, 960, 620, 960, 620 - dy, duration=0.40, anchor="center")
        time.sleep(0.35)
        target_y = y - dy

    input_ctl.click(client, x, target_y, anchor=anchor, raw=raw)
    time.sleep(0.55)
    tx, ty, ta = UI_POINTS["teleport_btn"]
    input_ctl.click(client, tx, ty, anchor=ta)
    time.sleep(1.2)

    t0 = time.time()
    arrived = False
    while (time.time() - t0) < timeout:
        img, geom = capture_canvas_np(client)
        st = analyze_frame(img, geom)
        if st["in_world_hud"] and not st["loading"]:
            arrived = True
            break
        time.sleep(0.6)

    return {"arrived": arrived, "elapsed_sec": round(time.time() - t0, 1)}


def dialog(client: BridgeClient, max_steps: int = 20, interval: float = 0.45) -> Dict[str, Any]:
    """Advance dialogue/cutscenes (Space + F + lower-right choice click) until open-world HUD returns."""
    steps = 0
    for _ in range(max_steps):
        img, geom = capture_canvas_np(client)
        st = analyze_frame(img, geom)
        if st["in_world_hud"] and not st["loading"]:
            return {"returned_to_hud": True, "steps": steps}
        input_ctl.press_key(client, "space", hold=0.05)
        time.sleep(0.12)
        input_ctl.press_key(client, "f", hold=0.05)
        time.sleep(0.10)
        input_ctl.click(client, 1350, 740, anchor="center")
        steps += 1
        time.sleep(interval)

    img, geom = capture_canvas_np(client)
    st = analyze_frame(img, geom)
    return {"returned_to_hud": st["in_world_hud"], "steps": steps}


def claim_daily(client: BridgeClient, tasks: int = 4) -> Dict[str, Any]:
    """Auto-claim F5 Daily Activity tasks + 5 milestone chests, then F2 Travelogue BP."""
    input_ctl.press_key(client, "f5", hold=0.06)
    time.sleep(1.6)

    rx, ry, ra = UI_POINTS["daily_row1_claim"]
    for _ in range(max(0, tasks)):
        input_ctl.click(client, rx, ry, anchor=ra)
        time.sleep(0.45)

    for key in ("daily_chest_20", "daily_chest_40", "daily_chest_60", "daily_chest_80", "daily_chest_100"):
        cx, cy, ca = UI_POINTS[key]
        input_ctl.click(client, cx, cy, anchor=ca)
        time.sleep(0.55)
        dismiss(client, clicks=1)
        time.sleep(0.25)

    input_ctl.press_key(client, "esc", hold=0.06)
    time.sleep(0.8)

    input_ctl.press_key(client, "f2", hold=0.06)
    time.sleep(1.1)
    bx, by, ba = UI_POINTS["bp_claim_all"]
    input_ctl.click(client, bx, by, anchor=ba)
    time.sleep(0.7)
    dismiss(client, clicks=1)
    time.sleep(0.4)

    tx, ty, ta = UI_POINTS["bp_rewards_tab"]
    input_ctl.click(client, tx, ty, anchor=ta)
    time.sleep(0.7)
    input_ctl.click(client, bx, by, anchor=ba)
    time.sleep(0.7)
    dismiss(client, clicks=1)
    time.sleep(0.4)

    input_ctl.press_key(client, "esc", hold=0.06)
    time.sleep(0.8)
    img, geom = capture_canvas_np(client)
    st = analyze_frame(img, geom)
    return {"ok": True, "claimed_daily_tasks": tasks, "in_world_hud": st["in_world_hud"], "red_dots": st["red_dots"]}


def claim_valley(client: BridgeClient, clicks: int = 2) -> Dict[str, Any]:
    """Open M -> 探索度 (1850, 815) -> 山谷秘藏 (1200, 795) -> claim unlocked milestone rewards."""
    input_ctl.press_key(client, "m", hold=0.06)
    time.sleep(1.0)
    ex, ey, ea = UI_POINTS["explore_progress"]
    input_ctl.click(client, ex, ey, anchor=ea)
    time.sleep(0.8)
    vx, vy, va = UI_POINTS["valley_treasure"]
    input_ctl.click(client, vx, vy, anchor=va)
    time.sleep(0.8)
    cx, cy, ca = UI_POINTS["valley_claim_lv1"]
    for _ in range(max(1, clicks)):
        input_ctl.click(client, cx, cy, anchor=ca)
        time.sleep(0.75)
        dismiss(client, clicks=1)
        time.sleep(0.45)
    for _ in range(3):
        input_ctl.press_key(client, "esc", hold=0.06)
        time.sleep(0.55)
    return {"ok": True, "panel": "valley_treasure", "clicks": clicks}


def claim_events(client: BridgeClient, clicks: int = 2) -> Dict[str, Any]:
    """Open F1 (活动) -> 星临旅记 (165, 890) -> claim available rewards safely."""
    input_ctl.press_key(client, "f1", hold=0.06)
    time.sleep(1.1)
    tx, ty, ta = UI_POINTS["f1_star_journal_tab"]
    input_ctl.click(client, tx, ty, anchor=ta)
    time.sleep(0.8)
    cx, cy, ca = UI_POINTS["f1_star_journal_claim"]
    for _ in range(max(1, clicks)):
        input_ctl.click(client, cx, cy, anchor=ca)
        time.sleep(0.7)
        dismiss(client, clicks=1)
        time.sleep(0.45)
    input_ctl.press_key(client, "esc", hold=0.06)
    time.sleep(0.6)
    return {"ok": True, "panel": "f1_star_journal", "clicks": clicks}


def claim_codex(client: BridgeClient, clicks: int = 3) -> Dict[str, Any]:
    """Open Esc -> 星临图志 (1345, 990) -> 调查奖励 (1835, 995) and claim star-level Codex rewards."""
    input_ctl.press_key(client, "esc", hold=0.06)
    time.sleep(0.9)
    ex, ey, ea = UI_POINTS["esc_codex"]
    input_ctl.click(client, ex, ey, anchor=ea)
    time.sleep(1.1)
    cx, cy, ca = UI_POINTS["codex_claim"]
    dx, dy, da = UI_POINTS["dismiss_low"]
    for _ in range(max(1, clicks)):
        input_ctl.click(client, cx, cy, anchor=ca)
        time.sleep(0.8)
        input_ctl.click(client, dx, dy, anchor=da)
        time.sleep(0.5)
    px, py, pa = UI_POINTS["panel_close"]
    input_ctl.click(client, px, py, anchor=pa)
    time.sleep(0.6)
    input_ctl.press_key(client, "esc", hold=0.06)
    time.sleep(0.5)
    return {"ok": True, "panel": "codex_investigation", "clicks": clicks}


def claim_journal(
    client: BridgeClient,
    tabs: Sequence[str] = ("home", "adventure", "companion", "trial"),
    clicks: int = 2,
    claim_milestones: bool = True,
) -> Dict[str, Any]:
    """Open Y (星之旅录), claim completed top-row tasks across tabs + unlocked milestone orbs."""
    input_ctl.press_key(client, "y", hold=0.06)
    time.sleep(1.0)
    visited: List[str] = []
    rx, ry, ra = UI_POINTS["journal_row1"]
    dx, dy, da = UI_POINTS["dismiss_low"]

    for name in tabs:
        key = name.strip().lower()
        if key not in JOURNAL_TABS:
            continue
        tx, ty, ta = JOURNAL_TABS[key]
        input_ctl.click(client, tx, ty, anchor=ta)
        time.sleep(0.65)
        visited.append(key)
        for _ in range(max(1, clicks)):
            input_ctl.click(client, rx, ry, anchor=ra)
            time.sleep(0.65)
            input_ctl.click(client, dx, dy, anchor=da)
            time.sleep(0.45)

    if claim_milestones:
        for mx in JOURNAL_MILESTONE_X:
            input_ctl.click(client, mx, 955, anchor="bc")
            time.sleep(0.55)
            input_ctl.click(client, dx, dy, anchor=da)
            time.sleep(0.35)

    input_ctl.press_key(client, "esc", hold=0.06)
    time.sleep(0.6)
    return {"ok": True, "panel": "y_star_journal", "tabs": visited, "milestones": claim_milestones}


def build_facility(client: BridgeClient, wait: float = 4.2, abort_fn=None) -> Dict[str, Any]:
    """Interact with a nearby Booster Facility (增效设施): handles both repair modal & side build panel."""
    if abort_fn is not None and abort_fn():
        return {"ok": False, "aborted": True}
    img, geom = capture_canvas_np(client)
    st = analyze_frame(img, geom)
    if st["in_world_hud"]:
        input_ctl.press_key(client, "f", hold=0.06)
        time.sleep(0.85)
        img, geom = capture_canvas_np(client)
        st = analyze_frame(img, geom)

    if abort_fn is not None and abort_fn():
        return {"ok": False, "aborted": True}
    if is_confirm_dialog(img, geom):
        cx, cy, ca = UI_POINTS["modal_confirm"]
        input_ctl.click(client, cx, cy, anchor=ca)
        time.sleep(wait)
        dismissed = dismiss(client, clicks=2, interval=0.5, abort_fn=abort_fn)
        if dismissed.get("aborted"):
            return {"ok": False, "aborted": True}
        return {"ok": True, "mode": "repair_modal"}

    if not st["in_world_hud"] and not st["loading"]:
        bx, by, ba = UI_POINTS["facility_build"]
        input_ctl.click(client, bx, by, anchor=ba)
        time.sleep(wait)
        if abort_fn is not None and abort_fn():
            return {"ok": False, "aborted": True}
        dx, dy, da = UI_POINTS["dismiss_low"]
        input_ctl.click(client, dx, dy, anchor=da)
        time.sleep(0.6)
        if abort_fn is not None and abort_fn():
            return {"ok": False, "aborted": True}
        input_ctl.press_key(client, "esc", hold=0.06)
        time.sleep(0.5)
        return {"ok": True, "mode": "build_panel"}

    return {"ok": False, "mode": "no_dialog", "hud": st}


def explore(
    client: BridgeClient,
    steps: int = 10,
    step_sec: float = 2.6,
    snap_dir: Optional[str] = None,
    yaw_px_per_deg: float = DEFAULT_YAW_PX_PER_DEG,
    require_unfocused: bool = False,
    abort_fn=None,
    sprint: bool = True,
    yaw_bias: float = 0.0,
) -> Dict[str, Any]:
    """Patrol with loot, combat, minimap stuck recovery and optional browser focus checks."""
    from . import nav

    log: List[Dict[str, Any]] = []
    stop_reason = "completed"
    if snap_dir:
        Path(snap_dir).mkdir(parents=True, exist_ok=True)

    def should_abort() -> bool:
        return bool((abort_fn is not None and abort_fn()) or (require_unfocused and is_game_foreground(client)))

    if should_abort():
        return {"steps": 0, "log": log, "aborted": True, "stop_reason": "focused_or_user_active"}
    previous, previous_geom = capture_canvas_np(client)
    aborted = False
    for step in range(1, max(0, steps) + 1):
        if should_abort():
            aborted = True
            stop_reason = "user_takeover"
            break
        hud = analyze_frame(previous, previous_geom)
        action = "move"
        result = None
        if hud["loading"]:
            time.sleep(1.5)
            action = "wait_loading"
        elif not hud["in_world_hud"]:
            input_ctl.press_key(client, "esc", hold=0.06)
            time.sleep(0.6)
            action = "recover_hud"
        elif hud["in_combat"]:
            result = combat(client, sec=6.0, switch=True, early_exit=True, abort_fn=should_abort)
            aborted = bool(result["aborted"])
            action = "combat"
        elif hud["interact_f"]:
            result = interact(client, taps=6, interval=0.16, abort_fn=should_abort)
            action = "interact"
        else:
            if yaw_bias:
                input_ctl.turn(client, yaw_bias, 0.0)
            result = move(client, "w", sec=step_sec, sprint=sprint, spam_f=True, abort_fn=should_abort)
            aborted = bool(result["aborted"])
        failure = nav.action_stop_reason(result) if result is not None else None
        if should_abort():
            failure = "user_takeover"
        if failure is not None:
            stop_reason = failure
            aborted = failure == "user_takeover"
            log.append({"step": step, "action": action, "stop_reason": failure, "result": result})
            break
        time.sleep(0.25)
        current, current_geom = capture_canvas_np(client)
        difference = minimap_diff(previous, current)
        stuck = action == "move" and difference < 3.2
        if stuck and not should_abort():
            input_ctl.turn(client, 115.0 * yaw_px_per_deg, 0.0)
            time.sleep(0.25)
            result = move(client, "w", sec=1.2, sprint=False, jump=True, spam_f=False, abort_fn=should_abort)
            failure = nav.action_stop_reason(result)
            if failure is not None:
                stop_reason = failure
            aborted = bool(result["aborted"])
        if snap_dir and not aborted and stop_reason == "completed":
            from PIL import Image
            save_snapshot(Image.fromarray(current), f"{snap_dir}/step_{step:02d}.jpg", scale=DEFAULT_SNAP_SCALE)
        log.append({
            "step": step,
            "action": action,
            "mm_diff": round(difference, 2),
            "stuck_recovered": stuck,
            "enemies": hud["enemy_count"],
            "interact_f": hud["interact_f"],
        })
        previous, previous_geom = current, current_geom
        if aborted or stop_reason != "completed":
            break
    return {"steps": len(log), "log": log, "aborted": aborted, "stop_reason": stop_reason}


def coop_explore(
    client: BridgeClient,
    idle_sec: float = 15.0,
    steps: int = 12,
    step_sec: float = 2.4,
    auto_exit_home: bool = True,
    max_wait: float = 90.0,
    snap_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Wait for browser inactivity and yield during movement when the user resumes input."""
    from . import nav

    install_user_activity_tracker(client)
    completed = 0
    yielded = 0
    home_exits = 0
    stop_reason = "completed"
    log: List[Dict[str, Any]] = []
    if snap_dir:
        Path(snap_dir).mkdir(parents=True, exist_ok=True)

    def should_abort() -> bool:
        return get_user_idle_sec(client) < 0.8

    for step in range(1, max(0, steps) + 1):
        started_waiting = time.monotonic()
        while get_user_idle_sec(client) < idle_sec:
            if time.monotonic() - started_waiting >= max(0.0, max_wait):
                return {"completed_steps": completed, "yield_waits": yielded, "home_exits": home_exits, "stop_reason": "user_active_timeout", "log": log}
            yielded += 1
            time.sleep(min(0.5, max(0.0, max_wait - (time.monotonic() - started_waiting))))
        if should_abort():
            yielded += 1
            stop_reason = "user_takeover"
            break
        frame, geom = capture_canvas_np(client)
        hud = analyze_frame(frame, geom)
        entry: Dict[str, Any] = {"step": step}
        if hud["loading"]:
            time.sleep(1.5)
            entry["action"] = "wait_loading"
        elif auto_exit_home and (is_home_ranch(frame, geom) or is_confirm_dialog(frame, geom)):
            if should_abort():
                yielded += 1
                stop_reason = "user_takeover"
                break
            result = exit_home_ranch(client, abort_fn=should_abort)
            entry.update(action="exit_home_ranch", result=result)
        elif not hud["in_world_hud"]:
            entry["action"] = "paused_non_hud"
            time.sleep(0.5)
        elif hud["in_combat"]:
            result = combat(client, sec=7.0, switch=True, abort_fn=should_abort)
            entry.update(action="combat", result=result)
        elif hud["near_kibo_puzzle"]:
            result = nav.solve_puzzle(client, abort_fn=should_abort)
            entry.update(action="solve_puzzle", result=result)
        else:
            pois = [poi for poi in nav.detect_minimap_pois(frame, geom) if not poi["completed"]]
            if pois and float(pois[0]["dist_px"]) > 18.0:
                result = nav.approach_poi(client, float(pois[0]["bearing_deg"]), walk_sec=step_sec, abort_fn=should_abort)
                entry.update(action="approach_poi", target_poi=pois[0], result=result)
            else:
                result = move(client, "w", sec=step_sec, sprint=True, spam_f=True, abort_fn=should_abort)
                entry.update(action="walk_collect", result=result)
        failure = nav.action_stop_reason(entry.get("result", {}))
        if should_abort():
            failure = "user_takeover"
        if failure is not None:
            stop_reason = failure
            if failure == "user_takeover":
                yielded += 1
                entry["yielded_to_user"] = True
            entry["stop_reason"] = failure
            log.append(entry)
            break
        completed += 1
        if entry["action"] == "exit_home_ranch":
            home_exits += 1
        if snap_dir:
            final, _ = capture_canvas_pil(client)
            entry["snap"] = str(save_snapshot(final, f"{snap_dir}/coop_{step:02d}.jpg", scale=DEFAULT_SNAP_SCALE))
        log.append(entry)
    return {"completed_steps": completed, "yield_waits": yielded, "home_exits": home_exits, "stop_reason": stop_reason, "log": log}


def keepalive(client: BridgeClient) -> Dict[str, Any]:
    """Send a tiny zero-drift camera wiggle to prevent WellLink's ~5min AFK disconnect (code=1020)."""
    input_ctl.turn(client, 4, 0, steps=1)
    time.sleep(0.05)
    input_ctl.turn(client, -4, 0, steps=1)
    return {"keepalive": True}


def reconnect(client: BridgeClient, timeout: float = 75.0) -> Dict[str, Any]:
    """Recover from WellLink AFK disconnect (code=1020) / lobby and enter open-world HUD."""
    t0 = time.time()
    steps: List[str] = []

    while (time.time() - t0) < timeout:
        ws = get_web_state(client)
        if ws.get("canvas"):
            img, geom = capture_canvas_np(client)
            st = analyze_frame(img, geom)
            if st["in_world_hud"]:
                return {"ready": True, "elapsed_sec": round(time.time() - t0, 1), "steps": steps}
            if not st["loading"]:
                cur = (ws.get("canvas") or {}).get("cursor_mode")
                if st["loading_stats"]["full_mean"] < 35.0:
                    input_ctl.click(client, 960, 540, anchor="center")
                    steps.append("click_title_screen")
                elif cur == "ui":
                    input_ctl.click(client, 960, 540, anchor="center")
                    steps.append("click_canvas_center")
            time.sleep(2.0)
        else:
            for label in ("确认", "确定", "重新连接", "继续游戏"):
                res = input_ctl.click_dom_text(client, label)
                if res.get("clicked"):
                    steps.append(f"click_dom:{label}")
                    time.sleep(0.8)
            res_start = input_ctl.click_dom_text(client, "开始游戏")
            if res_start.get("clicked"):
                steps.append("click_dom:开始游戏")
                time.sleep(4.0)
            else:
                time.sleep(1.5)

    return {"ready": False, "elapsed_sec": round(time.time() - t0, 1), "steps": steps}
