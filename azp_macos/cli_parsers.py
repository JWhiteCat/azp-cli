"""Domain-grouped argparse subparser builders for the macOS AZP CLI."""

from __future__ import annotations

import argparse
import os
from typing import Any, Callable, Mapping

from . import cloud, detector, navmesh, vision, web_win
from .bridge_auth import DEFAULT_BRIDGE_HOST, DEFAULT_URL_MATCH
from .nav_common import DEFAULT_YAW_PX_PER_DEG

HandlerMap = Mapping[str, Callable[[argparse.Namespace], Any]]


def _register_session_parsers(sub: argparse._SubParsersAction, h: HandlerMap) -> None:
    sp = sub.add_parser("cloud", help="Manage the game tab in macOS Chrome")
    lifecycle = sp.add_subparsers(dest="cloud_cmd", required=True)
    launch = lifecycle.add_parser("launch", help="Open or attach the game and set the viewport")
    launch.add_argument("--url", dest="cloud_url", default=argparse.SUPPRESS)
    launch.add_argument("--width", dest="cloud_width", type=int, default=argparse.SUPPRESS)
    launch.add_argument("--height", dest="cloud_height", type=int, default=argparse.SUPPRESS)
    lifecycle.add_parser("status", help="Inspect the current cloud session")
    lifecycle.add_parser("close", help="Close the attached game tab")
    lifecycle.add_parser("build", help="Show the Chrome runtime used on macOS")
    sp.set_defaults(func=h["cmd_cloud"])

    sp = sub.add_parser("bridge", help="Manage persistent local CDP bridge daemon")
    sp.add_argument("bridge_action", choices=["start", "stop", "status", "reattach"])
    sp.add_argument("--chrome-port", type=int, help="Existing browser's debugging port (default 9222)")
    sp.add_argument("--ws-url", default=None)
    sp.add_argument("--url-match", default=DEFAULT_URL_MATCH)
    sp.add_argument("--foreground", action="store_true")
    sp.set_defaults(func=h["cmd_bridge"])

    sp = sub.add_parser("resize-window", help="Resize Chrome window to target viewport (e.g. 1280 720 for 16:9)")
    sp.add_argument("width", type=int, nargs="?", default=1280)
    sp.add_argument("height", type=int, nargs="?", default=720)
    sp.set_defaults(func=h["cmd_resize_window"])

    sp = sub.add_parser("keepalive", help="Send tiny zero-drift wiggle to prevent WellLink AFK disconnect (code=1020)")
    sp.set_defaults(func=h["cmd_keepalive"])

    sp = sub.add_parser("reconnect", help="Recover from WellLink code=1020 / cloud lobby back to open-world HUD")
    sp.add_argument("--timeout", type=float, default=75.0)
    sp.set_defaults(func=h["cmd_reconnect"])


def _register_inspection_parsers(sub: argparse._SubParsersAction, h: HandlerMap) -> None:
    sp = sub.add_parser("status", help="Inspect bridge, canvas geometry, cursor mode, latency, HUD, Home Ranch, minimap & red_dots")
    sp.set_defaults(func=h["cmd_status"])

    for snap_name in ("snap", "bg-snap"):
        sp = sub.add_parser(snap_name, help="Capture pure <canvas> game frame (default compressed 0.67x JPEG ~17ms/128KB)")
        sp.add_argument("--out", required=True)
        sp.add_argument("--grid", action="store_true")
        sp.add_argument("--grid-step", type=int, default=160)
        sp.add_argument("--roi", nargs=4, type=int, metavar=("X1", "Y1", "X2", "Y2"))
        sp.add_argument("--scale", type=float, default=web_win.DEFAULT_SNAP_SCALE)
        sp.add_argument("--quality", type=int, default=int(web_win.DEFAULT_SNAP_QUALITY * 100))
        sp.add_argument("--full", action="store_true", help="Capture at full native canvas resolution (scale=1.0)")
        sp.set_defaults(func=h["cmd_snap"])

    sp = sub.add_parser("page-snap", help="Capture full Chrome viewport including web DOM overlays")
    sp.add_argument("--out", required=True)
    sp.add_argument("--grid", action="store_true")
    sp.add_argument("--grid-step", type=int, default=160)
    sp.add_argument("--scale", type=float, default=web_win.DEFAULT_SNAP_SCALE)
    sp.add_argument("--quality", type=int, default=int(web_win.DEFAULT_SNAP_QUALITY * 100))
    sp.add_argument("--full", action="store_true")
    sp.set_defaults(func=h["cmd_page_snap"])

    sp = sub.add_parser("mask-uid", help="Solid opaque mask over bottom-left UID region before committing screenshots")
    sp.add_argument("paths", nargs="+")
    sp.add_argument("--out", default=None)
    sp.add_argument("--color", nargs=3, type=int, default=list(vision.DEFAULT_UID_MASK_COLOR))
    sp.set_defaults(func=h["cmd_mask_uid"])

    sp = sub.add_parser("pois", help="Detect player camera compass heading (0=N) and minimap POI bearings")
    sp.set_defaults(func=h["cmd_pois"])

    sp = sub.add_parser("bg-test", help="Probe CDP camera input in a background game tab and restore the view")
    sp.set_defaults(func=h["cmd_bg_test"])

    sp = sub.add_parser("scan360", help="4-direction 360-degree panoramic scout (compressed JPEG)")
    sp.add_argument("--out-dir", default="snaps/scout")
    sp.add_argument("--prefix", default="s")
    sp.add_argument("--yaw-scale", type=float, default=DEFAULT_YAW_PX_PER_DEG)
    sp.add_argument("--yaw-step", type=float, help="Override the relative mouse delta per quarter turn")
    sp.add_argument("--scale", type=float, default=web_win.DEFAULT_SNAP_SCALE)
    sp.add_argument("--quality", type=int, default=int(web_win.DEFAULT_SNAP_QUALITY * 100))
    sp.set_defaults(func=h["cmd_scan360"])


def _register_control_parsers(sub: argparse._SubParsersAction, h: HandlerMap) -> None:
    sp = sub.add_parser("focus", help="Bring cloud game tab to front inside Chrome")
    sp.set_defaults(func=h["cmd_focus"])

    sp = sub.add_parser("key", help="Send keyboard key press via CDP Input.dispatchKeyEvent")
    sp.add_argument("key")
    sp.add_argument("--hold", type=float, default=0.06)
    sp.add_argument("--repeat", type=int, default=1)
    sp.add_argument("--interval", type=float, default=0.08)
    sp.set_defaults(func=h["cmd_key"])

    sp = sub.add_parser("click", help="Click canonical 1920x1080 (or --raw canvas) coordinates")
    sp.add_argument("x", type=float)
    sp.add_argument("y", type=float)
    sp.add_argument("--button", default="left", choices=["left", "right", "middle"])
    sp.add_argument("--anchor", default="auto", choices=["auto", "tl", "tc", "tr", "ml", "center", "mr", "bl", "bc", "br", "stretch"])
    sp.add_argument("--alt", action="store_true")
    sp.add_argument("--raw", action="store_true")
    sp.add_argument("--hold", type=float, default=0.05)
    sp.add_argument("--clicks", type=int, default=1)
    sp.set_defaults(func=h["cmd_click"])

    sp = sub.add_parser("hold", help="Hold one or more keys simultaneously for a duration")
    sp.add_argument("keys", nargs="+", help="One or more keys to hold (e.g. w shift)")
    sp.add_argument("--sec", type=float, default=1.0)
    sp.set_defaults(func=h["cmd_hold"])

    sp = sub.add_parser("type", help="Type text into Chrome cloud game (Unicode supported)")
    sp.add_argument("text")
    sp.add_argument("--char-delay", type=float, default=0.005)
    sp.set_defaults(func=h["cmd_type"])

    sp = sub.add_parser("find", help="Find text on screen via RapidOCR and return 1920x1080 boxes/centers")
    sp.add_argument("text", help="Substring (or exact text with --exact) to search for")
    sp.add_argument("--frame", default=None, help="Optional offline screenshot path")
    sp.add_argument("--roi", nargs=4, type=int, default=None, metavar=("X1", "Y1", "X2", "Y2"))
    sp.add_argument("--min-score", type=float, default=0.48)
    sp.add_argument("--exact", action="store_true")
    sp.set_defaults(func=h["cmd_find"])

    sp = sub.add_parser("click-text", help="Click web DOM text, or use --ocr for in-game text")
    sp.add_argument("text", help="Substring (or exact text with --exact) to click")
    sp.add_argument("--frame", default=None, help="Optional offline screenshot path")
    sp.add_argument("--roi", nargs=4, type=int, default=None, metavar=("X1", "Y1", "X2", "Y2"))
    sp.add_argument("--min-score", type=float, default=0.48)
    sp.add_argument("--exact", action="store_true")
    sp.add_argument("--index", type=int, default=0, help="Match index to click (default 0)")
    sp.add_argument("--button", default="left", choices=["left", "right", "middle"])
    sp.add_argument("--clicks", type=int, default=1)
    sp.add_argument("--hold", type=float, default=0.05)
    sp.add_argument("--ocr", action="store_true", help="Search inside the game frame using RapidOCR")
    sp.set_defaults(func=h["cmd_click_text"])

    sp = sub.add_parser("drag", help="Drag between coordinates (e.g., world map panning)")
    sp.add_argument("x1", type=float)
    sp.add_argument("y1", type=float)
    sp.add_argument("x2", type=float)
    sp.add_argument("y2", type=float)
    sp.add_argument("--duration", type=float, default=0.35)
    sp.add_argument("--steps", type=int, default=16)
    sp.add_argument("--button", default="left", choices=["left", "right", "middle"])
    sp.add_argument("--anchor", default="center")
    sp.add_argument("--raw", action="store_true")
    sp.set_defaults(func=h["cmd_drag"])

    sp = sub.add_parser("scroll", help="Send mouse wheel scroll (+up / -down)")
    sp.add_argument("delta", type=int)
    sp.add_argument("--at", nargs=2, type=float, metavar=("X", "Y"))
    sp.add_argument("--anchor", default="center")
    sp.add_argument("--raw", action="store_true")
    sp.set_defaults(func=h["cmd_scroll"])

    sp = sub.add_parser("move", help="Directional movement (w/a/s/d) with optional sprint/jump/F")
    sp.add_argument("--dir", default="w")
    sp.add_argument("--sec", type=float, default=1.5)
    sp.add_argument("--sprint", action="store_true")
    sp.add_argument("--jump", action="store_true")
    sp.add_argument("--spam-f", action="store_true")
    sp.set_defaults(func=h["cmd_move"])

    sp = sub.add_parser("walk", help="Walk character via WASD (alias of move without sprint)")
    sp.add_argument("--dir", default="w", help="Any combination of w/a/s/d")
    sp.add_argument("--sec", type=float, default=2.0)
    sp.add_argument("--jump", action="store_true")
    sp.add_argument("--spam-f", action="store_true")
    sp.set_defaults(func=h["cmd_move"], sprint=False)

    sp = sub.add_parser("run", help="Sprint character via WASD + Shift (alias of move --sprint)")
    sp.add_argument("--dir", default="w", help="Any combination of w/a/s/d")
    sp.add_argument("--sec", type=float, default=2.0)
    sp.add_argument("--jump", action="store_true")
    sp.add_argument("--spam-f", action="store_true")
    sp.set_defaults(func=h["cmd_move"], sprint=True)

    sp = sub.add_parser("turn", help="Relative 3D mouse camera rotation (works in background!)")
    sp.add_argument("--dx", type=float, required=True)
    sp.add_argument("--dy", type=float, default=0.0)
    sp.add_argument("--steps", type=int, default=None)
    sp.add_argument("--step-ms", type=int, default=16)
    sp.set_defaults(func=h["cmd_turn"])


def _register_gameplay_parsers(sub: argparse._SubParsersAction, h: HandlerMap) -> None:
    sp = sub.add_parser("mount", help="Toggle Kibo mount (T) or explicitly pick bird/wolf via hold-T wheel")
    sp.add_argument("--select", choices=["bird", "wolf"], default=None)
    sp.set_defaults(func=h["cmd_mount"])

    sp = sub.add_parser("exit-home", help="Exit 星临者的家园 (H -> 确认 -> wait for open-world HUD)")
    sp.add_argument("--timeout", type=float, default=25.0)
    sp.set_defaults(func=h["cmd_exit_home"])

    sp = sub.add_parser("home-harvest", help="Enter Home Ranch (H), one-click harvest 建筑管理 -> 一键收取, and return")
    sp.add_argument("--stay", action="store_true")
    sp.add_argument("--timeout", type=float, default=25.0)
    sp.set_defaults(func=h["cmd_home_harvest"])

    sp = sub.add_parser("interact", help="Rapid F tapping for chests, teleporters, pickups")
    sp.add_argument("--taps", type=int, default=5)
    sp.add_argument("--interval", type=float, default=0.18)
    sp.set_defaults(func=h["cmd_interact"])

    sp = sub.add_parser("goto-bearing", help="Align to compass bearing and sprint forward")
    sp.add_argument("deg", type=float)
    sp.add_argument("--sec", type=float, default=2.4)
    sp.add_argument("--no-sprint", action="store_true")
    sp.add_argument("--no-spam-f", action="store_true")
    sp.add_argument("--yaw-scale", type=float, default=DEFAULT_YAW_PX_PER_DEG)
    sp.set_defaults(func=h["cmd_goto_bearing"])

    sp = sub.add_parser("fly-bearing", help="3D flight navigation: mount (T), climb (Space), align compass, cruise, and optional safe Ctrl landing")
    sp.add_argument("deg", type=float)
    sp.add_argument("--sec", type=float, default=2.4)
    sp.add_argument("--climb", type=float, default=2.5, help="Initial vertical Space climb duration (sec)")
    sp.add_argument("--no-boost", action="store_true", help="Cruise without Shift speed boost for short precision hops")
    sp.add_argument("--land", action="store_true", help="Safely descend with Ctrl until ground touchdown and dismount (T)")
    sp.set_defaults(func=h["cmd_fly_bearing"])

    sp = sub.add_parser("land", help="Safely descend from flight with Ctrl until touchdown and dismount (T) after touchdown")
    sp.add_argument("--max-sec", type=float, default=6.5)
    sp.add_argument("--hover", action="store_true", help="Descend to ground without dismounting")
    sp.set_defaults(func=h["cmd_land"])

    sp = sub.add_parser("hunt-pois", help="Autonomous closed-loop minimap POI hunter (approach, flight climb, puzzle, facility, combat)")
    sp.add_argument("--steps", type=int, default=12)
    sp.add_argument("--max-dist", type=float, default=72.0)
    sp.add_argument("--no-fly", action="store_true", help="Disable automatic 3D flight escalation when blocked by cliffs")
    sp.add_argument("--idle-sec", type=float, default=0.0, help="When >0, yield on user activity")
    sp.add_argument("--snap-dir", default=None)
    sp.set_defaults(func=h["cmd_hunt_pois"])

    sp = sub.add_parser("world-map", help="Open 世界地图 and enter target region (charlulu / sprout_valley)")
    sp.add_argument("zone", choices=["charlulu", "sprout_valley"])
    sp.add_argument("--map-open", action="store_true")
    sp.set_defaults(func=h["cmd_world_map"])

    sp = sub.add_parser("teleport", help="Click map waypoint (with zoom-bar guard) -> 传送 -> wait for HUD")
    sp.add_argument("x", type=float)
    sp.add_argument("y", type=float)
    sp.add_argument("--map-open", action="store_true")
    sp.add_argument("--timeout", type=float, default=18.0)
    sp.add_argument("--anchor", default="center")
    sp.add_argument("--raw", action="store_true")
    sp.set_defaults(func=h["cmd_teleport"])

    sp = sub.add_parser("kibo-puzzle", help="Hold Q wheel and cast specific element")
    sp.add_argument("element", choices=["fire", "earth", "grass", "ice", "water", "thunder", "light"])
    sp.add_argument("--wait", type=float, default=2.8)
    sp.set_defaults(func=h["cmd_kibo_puzzle"])

    sp = sub.add_parser("solve-puzzle", help="Auto-cycle Kibo puzzle elements until Q glow clears")
    sp.add_argument("--elements", nargs="+", help="Elements separated by spaces or commas")
    sp.add_argument("--wait", type=float, default=2.6)
    sp.set_defaults(func=h["cmd_solve_puzzle"])

    sp = sub.add_parser("capture", help="Star-Bond Kibo capture (G -> LMB -> wait -> G)")
    sp.add_argument("--throws", type=int, default=1)
    sp.add_argument("--wait", type=float, default=3.5)
    sp.set_defaults(func=h["cmd_capture"])

    sp = sub.add_parser("combat", help="Active combat combo + post-loot")
    sp.add_argument("--sec", type=float, default=6.0)
    sp.add_argument("--no-switch", action="store_true")
    sp.add_argument("--no-early-exit", action="store_true")
    sp.add_argument("--no-kibo", action="store_true")
    sp.set_defaults(func=h["cmd_combat"])

    sp = sub.add_parser("solve-zuzanka", help="~150Hz canvas ROI CV solver for 搭建祖赞卡之梯")
    sp.add_argument("--max-drops", type=int, default=12)
    sp.add_argument("--lead", type=float, default=0.23)
    sp.add_argument("--settle", type=float, default=2.15)
    sp.add_argument("--tol", type=float, default=12.0)
    sp.add_argument("--target-x", type=float, default=960.0)
    sp.set_defaults(func=h["cmd_solve_zuzanka"])

    sp = sub.add_parser("solve-race", help="~25Hz canvas ROI steering solver for 坐骑挑战 (ONNX YOLO or anti-crystal CV)")
    sp.add_argument("--max-sec", type=float, default=65.0)
    sp.add_argument("--gain", type=float, default=0.35)
    sp.add_argument("--restart", action="store_true")
    sp.add_argument("--no-sprint", action="store_true")
    sp.add_argument("--model", default=None)
    sp.set_defaults(func=h["cmd_solve_race"])

    sp = sub.add_parser("solve-cabbage", help="~25Hz canvas ROI seed chaser for 变身菜鸡 (R-sonar + Space/Ctrl)")
    sp.add_argument("--max-sec", type=float, default=48.0)
    sp.add_argument("--gain", type=float, default=0.34)
    sp.add_argument("--model", default=None)
    sp.set_defaults(func=h["cmd_solve_cabbage"])

    sp = sub.add_parser("dialog", help="Advance dialogue/cutscenes until open-world HUD returns")
    sp.add_argument("--max", type=int, default=20)
    sp.add_argument("--interval", type=float, default=0.45)
    sp.set_defaults(func=h["cmd_dialog"])

    sp = sub.add_parser("dismiss", help="Dismiss full-screen reward popups (960, 920)")
    sp.add_argument("--clicks", type=int, default=2)
    sp.add_argument("--interval", type=float, default=0.35)
    sp.set_defaults(func=h["cmd_dismiss"])

    sp = sub.add_parser("farm-crystal", help="用现有体力刷结晶萃取并核对结算余额（官服 Chrome）")
    sp.set_defaults(func=h["cmd_farm_crystal"])

    sp = sub.add_parser("claim-daily", help="Auto-claim F5 Daily Activity + F2 Travelogue BP")
    sp.add_argument("--tasks", type=int, default=4)
    sp.set_defaults(func=h["cmd_claim_daily"])

    sp = sub.add_parser("claim-valley", help="Auto-claim M -> 探索度 -> 山谷秘藏 milestone rewards")
    sp.add_argument("--clicks", type=int, default=2)
    sp.set_defaults(func=h["cmd_claim_valley"])

    sp = sub.add_parser("claim-events", help="Safely claim F1 星临旅记 event rewards")
    sp.add_argument("--clicks", type=int, default=2)
    sp.set_defaults(func=h["cmd_claim_events"])

    sp = sub.add_parser("claim-codex", help="Claim Esc -> 星临图志 -> 调查奖励 star-level Codex rewards")
    sp.add_argument("--clicks", type=int, default=3)
    sp.set_defaults(func=h["cmd_claim_codex"])

    sp = sub.add_parser("claim-journal", help="Claim Y (星之旅录) completed tasks across tabs + milestone orbs")
    sp.add_argument("--tabs", nargs="*", default=None)
    sp.add_argument("--clicks", type=int, default=2)
    sp.add_argument("--no-milestones", action="store_true")
    sp.set_defaults(func=h["cmd_claim_journal"])

    sp = sub.add_parser("build-facility", help="Repair or build nearby Booster Facility (F -> 确认/建造)")
    sp.add_argument("--wait", type=float, default=4.2)
    sp.set_defaults(func=h["cmd_build_facility"])

    sp = sub.add_parser("explore", help="Autonomous patrol with F-loot, combat, and minimap-diff unstuck")
    sp.add_argument("--steps", type=int, default=10)
    sp.add_argument("--step-sec", type=float, default=2.6)
    sp.add_argument("--snap-dir", default=None)
    sp.add_argument("--yaw-scale", type=float, default=DEFAULT_YAW_PX_PER_DEG)
    sp.add_argument("--no-sprint", action="store_true")
    sp.add_argument("--yaw-bias", type=int, default=0)
    sp.set_defaults(func=h["cmd_explore"])

    sp = sub.add_parser("bg-explore", help="Zero-focus-hijack background exploration through the Chrome bridge")
    sp.add_argument("--steps", type=int, default=10)
    sp.add_argument("--step-sec", type=float, default=2.4)
    sp.add_argument("--snap-dir", default=None)
    sp.add_argument("--require-unfocused", action="store_true")
    sp.set_defaults(func=h["cmd_explore"], yaw_scale=DEFAULT_YAW_PX_PER_DEG)

    sp = sub.add_parser("coop-explore", help="Idle-aware cooperative background exploration loop (auto-exits Home Ranch)")
    sp.add_argument("--idle-sec", type=float, default=15.0)
    sp.add_argument("--steps", type=int, default=12)
    sp.add_argument("--step-sec", type=float, default=2.4)
    sp.add_argument("--no-exit-home", action="store_true")
    sp.add_argument("--max-wait", type=float, default=90.0)
    sp.add_argument("--snap-dir", default=None)
    sp.set_defaults(func=h["cmd_coop_explore"])


def _register_navmesh_parsers(sub: argparse._SubParsersAction, h: HandlerMap) -> None:
    sp = sub.add_parser("nav-bake", help="Bake 1920x1080 world map screenshot into cached 2.5D costmap")
    sp.add_argument("--map", required=True)
    sp.add_argument("--name", default="sprout_valley")
    sp.add_argument("--cell", type=int, default=6)
    sp.add_argument("--px-per-sec", type=float, default=34.0)
    sp.add_argument("--cache-dir", default=navmesh.DEFAULT_CACHE_DIR)
    sp.add_argument("--preview", default=None)
    sp.add_argument("--show-clearance", action="store_true")
    sp.set_defaults(func=h["cmd_nav_bake"])

    sp = sub.add_parser("nav-plan", help="Plan smoothed 8-connected A* path using baked 2.5D costmap")
    sp.add_argument("--name", default="sprout_valley")
    sp.add_argument("--start", nargs=2, type=float, required=True, metavar=("X", "Y"))
    sp.add_argument("--goal", nargs=2, type=float, required=True, metavar=("X", "Y"))
    sp.add_argument("--mode", choices=["ground", "fly"], default="ground")
    sp.add_argument("--no-smooth", action="store_true")
    sp.add_argument("--cache-dir", default=navmesh.DEFAULT_CACHE_DIR)
    sp.add_argument("--preview", default=None)
    sp.add_argument("--show-clearance", action="store_true")
    sp.add_argument("--clearance-weight", type=float, default=1.0)
    sp.add_argument("--no-push-through", action="store_true")
    sp.set_defaults(func=h["cmd_nav_plan"])

    sp = sub.add_parser("nav-obstacle", help="Inspect or mutate persisted online obstacle memory & 3D portals")
    sp.add_argument("op", choices=["add", "portal", "nogo-add", "nogo-del", "reset-push-through", "list", "clear"])
    sp.add_argument("--name", default="sprout_valley")
    sp.add_argument("--xy", nargs=2, type=float, default=None, metavar=("X", "Y"))
    sp.add_argument("--dst", nargs=2, type=float, default=None, metavar=("X2", "Y2"))
    sp.add_argument("--radius", type=float, default=24.0)
    sp.add_argument("--penalty", type=float, default=18.0)
    sp.add_argument("--action", default="jump")
    sp.add_argument("--cost", type=float, default=4.0)
    sp.add_argument("--reason", default="manual")
    sp.add_argument("--cache-dir", default=navmesh.DEFAULT_CACHE_DIR)
    sp.add_argument("--poly", nargs="+", type=float, metavar="COORD")
    sp.add_argument("--id", default="")
    sp.add_argument("--nogo-mode", choices=["ground", "all"], default="ground")
    sp.set_defaults(func=h["cmd_nav_obstacle"])

    sp = sub.add_parser("nav-localize", help="Localize player (x, y) on baked world map from minimap terrain correlation")
    sp.add_argument("--name", default="sprout_valley")
    sp.add_argument("--frame", default=None)
    sp.add_argument("--hint", nargs=2, type=float, default=None, metavar=("X", "Y"))
    sp.add_argument("--radius", type=float, default=260.0)
    sp.add_argument("--cache-dir", default=navmesh.DEFAULT_CACHE_DIR)
    sp.set_defaults(func=h["cmd_nav_localize"])

    sp = sub.add_parser("nav-goto", help="Closed-loop 2.5D A* navigation with online obstacle replanning")
    sp.add_argument("--name", default="sprout_valley")
    sp.add_argument("--goal", nargs=2, type=float, required=True, metavar=("X", "Y"))
    sp.add_argument("--start", nargs=2, type=float, default=None, metavar=("X", "Y"))
    sp.add_argument("--mode", choices=["ground", "fly"], default="ground")
    sp.add_argument("--max-legs", type=int, default=12)
    sp.add_argument("--arrive-px", type=float, default=28.0)
    sp.add_argument("--no-sprint", action="store_true")
    sp.add_argument("--no-spam-f", action="store_true")
    sp.add_argument("--mount", action="store_true")
    sp.add_argument("--cache-dir", default=navmesh.DEFAULT_CACHE_DIR)
    sp.add_argument("--clearance-weight", type=float, default=1.0)
    sp.add_argument("--trace-out", help="Save planned and measured trajectory (PNG and JSON)")
    sp.set_defaults(func=h["cmd_nav_goto"])


def _register_perception_parsers(sub: argparse._SubParsersAction, h: HandlerMap) -> None:
    sp = sub.add_parser("ocr", help="Run optional RapidOCR on live cloud frame or offline image ROI")
    sp.add_argument("--frame", default=None)
    sp.add_argument("--roi", nargs=4, type=int, default=None, metavar=("X1", "Y1", "X2", "Y2"))
    sp.add_argument("--min-score", type=float, default=0.48)
    sp.set_defaults(func=h["cmd_ocr"])

    sp = sub.add_parser("read-f", help="Read active [F] interact prompt and classify target")
    sp.add_argument("--frame", default=None)
    sp.set_defaults(func=h["cmd_read_f"])

    sp = sub.add_parser("hud-markers", help="Detect 3D floating markers (chest/challenge/wumi/egg) + optional OCR distance")
    sp.add_argument("--frame", default=None)
    sp.add_argument("--kinds", nargs="*", default=None)
    sp.add_argument("--threshold", type=float, default=0.74)
    sp.add_argument("--no-ocr", action="store_true")
    sp.set_defaults(func=h["cmd_hud_markers"])

    sp = sub.add_parser("map-pois", help="Extract world-map POIs (Star Veins, locked facilities, shops, bosses)")
    sp.add_argument("--frame", default=None)
    sp.add_argument("--ocr", action="store_true")
    sp.set_defaults(func=h["cmd_map_pois"])

    sp = sub.add_parser("check-anomaly", help="Detect death revive / tutorial / confirm dialog / build panel / floating tip")
    sp.add_argument("--frame", default=None)
    sp.add_argument("--no-ocr", action="store_true")
    sp.set_defaults(func=h["cmd_check_anomaly"])

    sp = sub.add_parser("recover", help="Automatically recover from anomalous screen back to open-world HUD")
    sp.add_argument("--auto-confirm", action="store_true")
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("--frame", default=None)
    sp.set_defaults(func=h["cmd_recover"])

    sp = sub.add_parser("yolo-detect", help="Run optional ONNX YOLO (models/azp_yolo.onnx) or hybrid CV/template fallback")
    sp.add_argument("--frame", default=None)
    sp.add_argument("--model", default=detector.DEFAULT_MODEL_PATH)
    sp.add_argument("--conf", type=float, default=0.35)
    sp.add_argument("--classes", nargs="*", default=None)
    sp.add_argument("--ocr", action="store_true")
    sp.set_defaults(func=h["cmd_yolo_detect"])

    sp = sub.add_parser("yolo-bench", help="Benchmark ONNXRuntime or hybrid detector inference latency")
    sp.add_argument("--frame", default=None)
    sp.add_argument("--model", default=detector.DEFAULT_MODEL_PATH)
    sp.add_argument("--conf", type=float, default=0.35)
    sp.add_argument("--runs", type=int, default=5)
    sp.set_defaults(func=h["cmd_yolo_bench"])

    sp = sub.add_parser("yolo-init-dataset", help="Bootstrap UID-masked Ultralytics dataset from snaps/")
    sp.add_argument("--out", default=detector.DEFAULT_DATASET_DIR)
    sp.add_argument("--snaps", default="snaps")
    sp.add_argument("--val-ratio", type=float, default=0.15)
    sp.add_argument("--max-images", type=int, default=120)
    sp.add_argument("--no-mask-uid", action="store_true")
    sp.set_defaults(func=h["cmd_yolo_init_dataset"])

    sp = sub.add_parser("yolo-prelabel", help="Auto-generate initial YOLO .txt labels via HybridDetector")
    sp.add_argument("--dataset", default=detector.DEFAULT_DATASET_DIR)
    sp.add_argument("--min-score", type=float, default=0.76)
    sp.set_defaults(func=h["cmd_yolo_prelabel"])

    sp = sub.add_parser("route-validate", help="Validate AzurAssistant route JSON file(s) or directory")
    sp.add_argument("routes", nargs="+")
    sp.add_argument("--assets-dir", default=None)
    sp.add_argument("--verify-hashes", action="store_true")
    sp.add_argument("--require-all-indexes", action="store_true")
    sp.add_argument("--schema-only", action="store_true")
    sp.set_defaults(func=h["cmd_route_validate"])

    sp = sub.add_parser("route-locate", help="Locate atlas map & pixel coordinates via AZTD/AZMF indexes")
    sp.add_argument("--assets-dir", default=None)
    sp.add_argument("--frame", default=None)
    sp.add_argument("--map-id", default=None)
    sp.add_argument("--hint", nargs=2, type=float, default=None, metavar=("X", "Y"))
    sp.add_argument("--radius", type=float, default=240.0)
    sp.add_argument("--local-map", action="store_true")
    sp.add_argument("--no-player", action="store_true")
    sp.add_argument("--sift", action="store_true")
    sp.set_defaults(func=h["cmd_route_locate"])


def build_parser(handlers: HandlerMap) -> argparse.ArgumentParser:
    """Build the complete macOS AZP CLI argument parser."""
    p = argparse.ArgumentParser(prog="azp.py", description="Azur Promilia automation for macOS (Chrome CDP)")
    p.add_argument("--bridge-host", default=DEFAULT_BRIDGE_HOST)
    p.add_argument("--bridge-port", type=int, help="Local bridge port (isolated: 19223, existing: 19222)")
    p.add_argument(
        "--browser",
        choices=("isolated", "existing"),
        default=os.environ.get("AZP_BROWSER", "isolated"),
        help="Use AZP's dedicated Chrome profile (default) or attach to your existing browser",
    )
    p.add_argument(
        "--backend",
        type=cloud.normalize_backend_name,
        choices=["cloud", "pc"],
        default=os.environ.get("AZP_BACKEND", "cloud"),
        help="cloud (default, also cloud_web/cloudweb). pc requires Windows.",
    )
    p.add_argument("--cloud-url", help="Cloud URL or preset (manjuu, manjuu-alt, 163)")
    p.add_argument("--cloud-width", type=int, help="Cloud viewport width on launch")
    p.add_argument("--cloud-height", type=int, help="Cloud viewport height on launch")
    sub = p.add_subparsers(dest="cmd", required=True)

    _register_session_parsers(sub, handlers)
    _register_inspection_parsers(sub, handlers)
    _register_control_parsers(sub, handlers)
    _register_gameplay_parsers(sub, handlers)
    _register_navmesh_parsers(sub, handlers)
    _register_perception_parsers(sub, handlers)
    return p
