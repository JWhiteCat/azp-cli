"""World map teleportation, zone switching, and Home Ranch operations."""
from __future__ import annotations

import time
from typing import Dict

import numpy as np

from . import input_ctl as ctl
from . import minimap
from . import vision
from .win import GameWindow, capture_client, find_game_window, focus_game

# Calibrated world-overview zone coordinates on 1920x1080 map after clicking 世界地图 (1810, 950)
WORLD_ZONES: Dict[str, tuple[int, int]] = {
    "charlulu": (800, 680),       # 夏露露村
    "sprout_valley": (910, 440),  # 新芽山谷
}


def wait_for_hud(timeout: float = 18.0, poll: float = 0.6) -> Dict[str, object]:
    """Poll until open-world HUD returns (e.g. after teleporting or loading)."""
    gw = find_game_window()
    t0 = time.time()
    last_hud: Dict[str, object] = {}
    while time.time() - t0 < timeout:
        img = capture_client(gw=gw)
        last_hud = vision.check_hud_state(img)
        if last_hud["in_world_hud"]:
            return {"ok": True, "elapsed": round(time.time() - t0, 2), "hud": last_hud}
        time.sleep(poll)
    return {"ok": False, "elapsed": round(time.time() - t0, 2), "hud": last_hud}


def _dismiss_map_drawer_if_open(gw: GameWindow) -> bool:
    """Dismiss a right-hand parchment drawer (标记点 / facility card) if already open on the world map.

    When a parchment drawer is visible, the first click anywhere on the map only closes it
    instead of selecting the waypoint or region button.
    """
    cur_arr = vision.to_rgb_1080(capture_client(gw=gw))
    drawer = cur_arr[120:320, 1520:1860]
    spread = np.max(drawer, axis=2).astype(np.int16) - np.min(drawer, axis=2).astype(np.int16)
    if float(drawer.mean()) > 205.0 and float(spread.mean()) < 22.0:
        ctl.mouse_click_client(500, 500, gw=gw)
        time.sleep(0.45)
        return True
    return False


def map_teleport(map_x: float, map_y: float, open_map_first: bool = True, timeout: float = 18.0) -> Dict[str, object]:
    """Click a waypoint at (map_x, map_y) on the 1920x1080 map, click 传送 (1670, 1000), and wait for HUD.

    Automatically pans the map upward first if ``map_y >= 885`` so the bottom zoom bar never intercepts the click.
    """
    gw = focus_game()
    if open_map_first:
        ctl.tap("m", hold=0.06, after=0.85)
    else:
        _dismiss_map_drawer_if_open(gw)
    click_x, click_y = float(map_x), float(map_y)
    dragged_dy = 0.0
    if click_y >= 885.0:
        dragged_dy = 600.0 - click_y  # negative -> drag map upward
        ctl.mouse_drag_client(960, 720, 960, 720 + dragged_dy, duration=0.35, steps=16, gw=gw)
        time.sleep(0.45)
        click_y = 600.0
    ctl.mouse_click_client(click_x, click_y, gw=gw)
    time.sleep(0.8)
    ctl.mouse_click_client(1665, 975, gw=gw)
    time.sleep(1.5)
    res = wait_for_hud(timeout=timeout)
    return {"ok": res["ok"], "target": [map_x, map_y], "clicked": [click_x, click_y], "dragged_dy": dragged_dy, "wait": res}


def switch_world_zone(zone: str, open_map_first: bool = True) -> Dict[str, object]:
    """Open map -> click 世界地图 (1810, 950) -> enter target region map."""
    key = zone.lower().strip()
    if key not in WORLD_ZONES:
        raise ValueError(f"Unknown zone {zone!r}. Valid: {list(WORLD_ZONES)}")
    gw = focus_game()
    if open_map_first:
        ctl.tap("m", hold=0.06, after=0.85)
    else:
        _dismiss_map_drawer_if_open(gw)
    ctl.mouse_click_client(1810, 950, gw=gw)
    time.sleep(0.85)
    zx, zy = WORLD_ZONES[key]
    ctl.mouse_click_client(zx, zy, gw=gw)
    time.sleep(0.9)
    return {"ok": True, "zone": key, "click": [zx, zy]}


def exit_home_ranch(timeout: float = 25.0) -> Dict[str, object]:
    """Exit Home Ranch (星临者的家园) via H -> 确认 (1245, 660) and wait for open-world HUD."""
    gw = focus_game()
    img = capture_client(gw=gw)
    if vision.is_confirm_dialog(img):
        ctl.mouse_click_client(1245, 660, gw=gw)
        time.sleep(0.8)
    else:
        ctl.tap("h", hold=0.06, after=0.9)
        chk = capture_client(gw=gw)
        if vision.is_confirm_dialog(chk):
            ctl.mouse_click_client(1245, 660, gw=gw)
            time.sleep(0.8)
    wait_res = wait_for_hud(timeout=timeout, poll=0.8)
    return {"ok": wait_res["ok"], "wait": wait_res}


def home_harvest(return_to_world: bool = True, timeout: float = 25.0) -> Dict[str, object]:
    """Enter Home Ranch (H), one-click harvest all production buildings (G -> 建筑管理 -> 一键收取), and optionally exit.

    Live-verified to collect accumulated 尘石 (Dust Stone), 风铜矿, wood, crops, and all 7 elemental crystals.
    """
    gw = focus_game()
    img = capture_client(gw=gw)
    entered = False
    if not minimap.is_home_ranch(img):
        ctl.tap("h", hold=0.06, after=1.1)
        chk = capture_client(gw=gw)
        if vision.is_confirm_dialog(chk):
            ctl.mouse_click_client(1245, 660, gw=gw)
            entered = True
            t0 = time.time()
            while time.time() - t0 < timeout:
                time.sleep(0.8)
                cur = capture_client(gw=gw)
                if minimap.is_home_ranch(cur):
                    break
        else:
            return {"ok": False, "error": "home_enter_dialog_not_shown"}

    # Open 家园中枢 (G) -> 建筑管理 (180, 730) -> 一键收取 (105, 895)
    ctl.tap("g", hold=0.06, after=1.1)
    ctl.mouse_click_client(180, 730, gw=gw)
    time.sleep(1.0)
    ctl.mouse_click_client(105, 895, gw=gw)
    time.sleep(1.2)
    # Close 收获物品 popup X (1855, 245) and dismiss any Home Ranch level-up banner (960, 950)
    ctl.mouse_click_client(1855, 245, gw=gw)
    time.sleep(0.8)
    ctl.mouse_click_client(960, 950, gw=gw)
    time.sleep(0.6)
    ctl.mouse_click_client(960, 950, gw=gw)
    time.sleep(0.5)
    # Exit 建筑管理 & 家园中枢 cleanly without overshooting into the Esc pause menu
    for _ in range(3):
        if minimap.is_home_ranch(capture_client(gw=gw)):
            break
        ctl.tap("esc", hold=0.06, after=0.7)

    exit_res = exit_home_ranch(timeout=timeout) if return_to_world else None
    return {
        "ok": True if exit_res is None else bool(exit_res["ok"]),
        "entered_home": entered,
        "returned_to_world": return_to_world,
        "exit": exit_res,
    }


__all__ = [
    "WORLD_ZONES",
    "exit_home_ranch",
    "home_harvest",
    "map_teleport",
    "switch_world_zone",
    "wait_for_hud",
]
