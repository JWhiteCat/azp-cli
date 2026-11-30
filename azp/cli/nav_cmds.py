"""Navigation, flight, POI hunting, and 2.5D navmesh CLI subcommands."""
from __future__ import annotations

import argparse
import os

from .common import DEFAULT_CACHE_DIR, KIBO_ELEMENTS, _is_cloud, _out


def cmd_pois(args: argparse.Namespace) -> None:
    from azp import nav, vision
    from azp.win import capture_client, find_game_window

    gw = find_game_window()
    img = capture_client(gw=gw)
    _out(
        {
            "backend": "cloud" if _is_cloud(args) else "pc",
            "heading_deg": nav.estimate_player_heading(img),
            "hud": vision.check_hud_state(img),
            "pois": nav.detect_minimap_pois(img),
        }
    )


def cmd_solve_puzzle(args: argparse.Namespace) -> None:
    from azp import nav

    els = args.elements if args.elements else None
    res = nav.solve_puzzle_auto(elements=els, wait_after=args.wait)
    _out(res)


def cmd_tab_scan(args: argparse.Namespace) -> None:
    from azp import nav

    kinds = tuple(args.kinds) if args.kinds else ("chest", "challenge", "wumi", "egg")
    res = nav.tab_scan_markers(
        kinds=kinds,
        ocr_distance=args.ocr,
        wait_sec=args.wait,
        press_tab=not args.no_tab,
    )
    _out(res)


def cmd_tab_loot(args: argparse.Namespace) -> None:
    from azp import nav

    kinds = tuple(args.kinds) if args.kinds else ("chest", "wumi")
    res = nav.tab_loot_loop(
        steps=args.steps,
        kinds=kinds,
        max_turn_dx=args.max_turn,
        snap_dir=args.snap_dir,
    )
    _out(res)


def cmd_goto_bearing(args: argparse.Namespace) -> None:
    from azp import nav

    res = nav.approach_poi(
        target_bearing=args.deg,
        walk_sec=args.sec,
        sprint=not args.no_sprint,
        spam_f=not args.no_spam_f,
    )
    _out(res)


def cmd_fly_bearing(args: argparse.Namespace) -> None:
    from azp import nav

    res = nav.fly_to_bearing(
        target_bearing=args.deg,
        fly_sec=args.sec,
        climb_sec=args.climb,
        boost=not args.no_boost,
        land=args.land,
    )
    _out(res)


def cmd_land(args: argparse.Namespace) -> None:
    from azp import nav

    res = nav.safe_land(max_sec=args.max_sec, dismount=not args.hover)
    _out(res)


def cmd_hunt_pois(args: argparse.Namespace) -> None:
    from azp import nav

    res = nav.hunt_pois(
        steps=args.steps,
        max_dist=args.max_dist,
        allow_fly=not args.no_fly,
        idle_sec=args.idle_sec,
        snap_dir=args.snap_dir,
    )
    _out(res)


def cmd_sweep_area(args: argparse.Namespace) -> None:
    from azp import poi_hunter

    kinds = tuple(args.kinds) if args.kinds else ("chest", "wumi", "challenge")
    res = poi_hunter.sweep_area(
        hops=args.hops,
        hop_sec=args.hop_sec,
        climb_sec=args.climb,
        bearings=args.bearings,
        tab_steps=args.tab_steps,
        poi_steps=args.poi_steps,
        kinds=kinds,
        max_dist=args.max_dist,
    )
    _out(res)


def cmd_nav_bake(args: argparse.Namespace) -> None:
    from PIL import Image
    from azp import navmesh

    im = Image.open(args.map)
    cmap = navmesh.CostMap25D.bake_from_image(
        im,
        name=args.name,
        cell_size=args.cell,
        source_image=args.map,
        px_per_sec=args.px_per_sec,
    )
    saved = cmap.save(cache_dir=args.cache_dir)
    if args.preview:
        cmap.render_debug_overlay(
            base_image=im,
            mode="ground",
            out_path=args.preview,
            show_clearance=args.show_clearance,
        )
    _out(
        {
            "ok": True,
            "name": cmap.name,
            "grid_shape": [cmap.gh, cmap.gw],
            "cell_size": cmap.cell_size,
            "stats": cmap.terrain_stats(),
            "saved": saved,
            "preview": args.preview,
        }
    )


def cmd_nav_plan(args: argparse.Namespace) -> None:
    from PIL import Image
    from azp import navmesh

    cmap = navmesh.CostMap25D.load(args.name, cache_dir=args.cache_dir)
    plan = cmap.find_path(
        (args.start[0], args.start[1]),
        (args.goal[0], args.goal[1]),
        mode=args.mode,
        smooth=not args.no_smooth,
        clearance_weight=args.clearance_weight,
        allow_push_through=not args.no_push_through,
    )
    if args.preview:
        base_im = Image.open(cmap.source_image) if (cmap.source_image and os.path.isfile(cmap.source_image)) else None
        cmap.render_debug_overlay(
            base_image=base_im,
            path_result=plan,
            mode=args.mode,
            out_path=args.preview,
            show_clearance=args.show_clearance,
        )
        plan["preview"] = args.preview
    _out(plan)


def cmd_nav_obstacle(args: argparse.Namespace) -> None:
    from azp import navmesh

    cmap = navmesh.CostMap25D.load(args.name, cache_dir=args.cache_dir)
    mem_path = os.path.join(args.cache_dir, f"{cmap.name}_memory.json")
    if args.op == "add":
        if args.xy is None:
            raise SystemExit("nav-obstacle add requires --xy X Y")
        rec = cmap.memory.record_obstacle(
            args.xy[0],
            args.xy[1],
            radius=args.radius,
            penalty=args.penalty,
            reason=args.reason,
        )
        cmap.memory.save(mem_path)
        _out({"ok": True, "op": "add", "record": rec.__dict__, "total": len(cmap.memory.obstacles)})
    elif args.op == "portal":
        if args.xy is None or args.dst is None:
            raise SystemExit("nav-obstacle portal requires --xy X1 Y1 --dst X2 Y2")
        edge = cmap.memory.add_portal(
            args.xy[0], args.xy[1], args.dst[0], args.dst[1], action=args.action, cost=args.cost, label=args.reason
        )
        cmap.memory.save(mem_path)
        _out({"ok": True, "op": "portal", "edge": edge.__dict__, "total": len(cmap.memory.portals)})
    elif args.op == "nogo-add":
        if not args.poly or len(args.poly) < 6 or len(args.poly) % 2 != 0:
            raise SystemExit("nav-obstacle nogo-add requires --poly X1 Y1 X2 Y2 X3 Y3 ... (even count >= 6)")
        pts = [(args.poly[i], args.poly[i + 1]) for i in range(0, len(args.poly), 2)]
        zone = cmap.memory.add_nogo(pts, zone_id=args.id, mode=args.nogo_mode, label=args.reason)
        cmap.memory.save(mem_path)
        _out({"ok": True, "op": "nogo-add", "zone": zone.__dict__, "total": len(cmap.memory.nogo_zones)})
    elif args.op == "nogo-del":
        if not args.id:
            raise SystemExit("nav-obstacle nogo-del requires --id ZONE_ID")
        removed = cmap.memory.remove_nogo(args.id)
        cmap.memory.save(mem_path)
        _out({"ok": bool(removed), "op": "nogo-del", "id": args.id, "removed": bool(removed), "total": len(cmap.memory.nogo_zones)})
    elif args.op == "reset-push-through":
        count = cmap.memory.reset_push_through()
        cmap.memory.save(mem_path)
        _out({"ok": True, "op": "reset-push-through", "reset_count": count, "total": len(cmap.memory.obstacles)})
    elif args.op == "clear":
        cmap.memory.clear()
        cmap.memory.save(mem_path)
        _out({"ok": True, "op": "clear"}, indent=None)
    else:
        _out({"ok": True, "op": "list", "memory": cmap.memory.to_dict()})


def cmd_nav_localize(args: argparse.Namespace) -> None:
    from PIL import Image
    from azp import navmesh

    cmap = navmesh.CostMap25D.load(args.name, cache_dir=args.cache_dir)
    if args.frame:
        frame = Image.open(args.frame)
    else:
        from azp.win import capture_client, find_game_window

        gw = find_game_window()
        frame = capture_client(gw=gw)
    hint = (args.hint[0], args.hint[1]) if args.hint else None
    res = cmap.localize_minimap(frame, hint_xy=hint, search_radius_px=args.radius)
    _out(res)


def cmd_nav_goto(args: argparse.Namespace) -> None:
    from azp import navmesh

    cmap = navmesh.CostMap25D.load(args.name, cache_dir=args.cache_dir)
    start_xy = (args.start[0], args.start[1]) if args.start else None
    res = navmesh.navigate_with_costmap(
        cmap,
        goal_xy=(args.goal[0], args.goal[1]),
        start_xy=start_xy,
        mode=args.mode,
        max_legs=args.max_legs,
        arrive_px=args.arrive_px,
        sprint=not args.no_sprint,
        spam_f=not args.no_spam_f,
        mount=args.mount,
        cache_dir=args.cache_dir,
        trace_out=args.trace_out,
        clearance_weight=args.clearance_weight,
    )
    _out(res)


def register_parsers(sub: argparse._SubParsersAction) -> None:
    s = sub.add_parser("pois", help="Detect player heading and clustered minimap POI bearings")
    s.set_defaults(func=cmd_pois)

    s = sub.add_parser("solve-puzzle", help="Auto-solve nearby Kibo puzzle by cycling elements until Q glow clears")
    s.add_argument("--elements", nargs="+", choices=list(KIBO_ELEMENTS))
    s.add_argument("--wait", type=float, default=2.6)
    s.set_defaults(func=cmd_solve_puzzle)

    s = sub.add_parser("goto-bearing", help="Align to compass bearing (0=N,90=E,180=S,270=W) and sprint forward")
    s.add_argument("deg", type=float)
    s.add_argument("--sec", type=float, default=2.4)
    s.add_argument("--no-sprint", action="store_true")
    s.add_argument("--no-spam-f", action="store_true", help="Disable F tapping while walking (e.g., walking away from a modal building)")
    s.set_defaults(func=cmd_goto_bearing)

    s = sub.add_parser("fly-bearing", help="3D flight navigation: mount (T), climb (Space), align compass, cruise, and optional safe Ctrl landing")
    s.add_argument("deg", type=float)
    s.add_argument("--sec", type=float, default=2.4)
    s.add_argument("--climb", type=float, default=2.5, help="Initial vertical Space climb duration (sec)")
    s.add_argument("--no-boost", action="store_true", help="Cruise without Shift speed boost for short precision hops")
    s.add_argument("--land", action="store_true", help="Safely descend with Ctrl until ground touchdown and dismount (T)")
    s.set_defaults(func=cmd_fly_bearing)

    s = sub.add_parser("land", help="Safely descend from flight with Ctrl until touchdown and dismount (T) with zero fall damage")
    s.add_argument("--max-sec", type=float, default=6.5)
    s.add_argument("--hover", action="store_true", help="Descend to ground without dismounting")
    s.set_defaults(func=cmd_land)

    s = sub.add_parser("nav-bake", help="Bake a 1920x1080 world-map screenshot into a cached 2.5D costmap")
    s.add_argument("--map", required=True, help="World map screenshot PNG path")
    s.add_argument("--name", default="sprout_valley", help="Cache map ID")
    s.add_argument("--cell", type=int, default=6, help="Grid cell size in map pixels (default 6 -> 320x180)")
    s.add_argument("--px-per-sec", type=float, default=34.0, help="Calibrated sprint speed in map pixels/sec")
    s.add_argument("--cache-dir", default=DEFAULT_CACHE_DIR)
    s.add_argument("--preview", default=None, help="Optional PNG path to save color-coded costmap preview")
    s.add_argument("--show-clearance", action="store_true", help="Overlay EDT clearance corridors on --preview image")
    s.set_defaults(func=cmd_nav_bake)

    s = sub.add_parser("nav-plan", help="Plan an A* path on a baked 2.5D costmap (with obstacle memory)")
    s.add_argument("--name", default="sprout_valley")
    s.add_argument("--start", nargs=2, type=float, required=True, metavar=("X", "Y"))
    s.add_argument("--goal", nargs=2, type=float, required=True, metavar=("X", "Y"))
    s.add_argument("--mode", choices=["ground", "fly"], default="ground")
    s.add_argument("--no-smooth", action="store_true")
    s.add_argument("--clearance-weight", type=float, default=1.0, help="EDT clearance weighting factor (0 disables clearance bias)")
    s.add_argument("--no-push-through", action="store_true", help="Disable automatic push-through fallback when online obstacles seal the only corridor")
    s.add_argument("--show-clearance", action="store_true", help="Overlay EDT clearance corridors on --preview image")
    s.add_argument("--cache-dir", default=DEFAULT_CACHE_DIR)
    s.add_argument("--preview", default=None, help="Optional PNG path to render path overlay")
    s.set_defaults(func=cmd_nav_plan)

    s = sub.add_parser("nav-obstacle", help="Manage online obstacle memory, static No-Go polygons & 3D portal edges for a costmap")
    s.add_argument("op", choices=["list", "add", "portal", "nogo-add", "nogo-del", "reset-push-through", "clear"])
    s.add_argument("--name", default="sprout_valley")
    s.add_argument("--xy", nargs=2, type=float, default=None, metavar=("X", "Y"))
    s.add_argument("--dst", nargs=2, type=float, default=None, metavar=("X2", "Y2"))
    s.add_argument("--poly", nargs="+", type=float, default=None, metavar="COORD", help="Flat polygon vertices X1 Y1 X2 Y2 X3 Y3 ... for nogo-add")
    s.add_argument("--id", type=str, default="", help="Zone ID for nogo-add / nogo-del")
    s.add_argument("--nogo-mode", choices=("ground", "all"), default="ground", help="Mode blocked by the static No-Go polygon")
    s.add_argument("--radius", type=float, default=24.0)
    s.add_argument("--penalty", type=float, default=18.0)
    s.add_argument("--action", default="jump", choices=["jump", "mushroom", "teleport", "fly"])
    s.add_argument("--cost", type=float, default=4.0)
    s.add_argument("--reason", default="manual")
    s.add_argument("--cache-dir", default=DEFAULT_CACHE_DIR)
    s.set_defaults(func=cmd_nav_obstacle)

    s = sub.add_parser("nav-localize", help="Localize player (x, y) on a baked world map from minimap terrain")
    s.add_argument("--name", default="sprout_valley")
    s.add_argument("--frame", default=None, help="Optional offline screenshot path (captures live window if omitted)")
    s.add_argument("--hint", nargs=2, type=float, default=None, metavar=("X", "Y"))
    s.add_argument("--radius", type=float, default=240.0)
    s.add_argument("--cache-dir", default=DEFAULT_CACHE_DIR)
    s.set_defaults(func=cmd_nav_localize)

    s = sub.add_parser("nav-goto", help="Closed-loop 2.5D A* navigation with online obstacle learning & replanning")
    s.add_argument("--name", default="sprout_valley")
    s.add_argument("--goal", nargs=2, type=float, required=True, metavar=("X", "Y"))
    s.add_argument("--start", nargs=2, type=float, default=None, metavar=("X", "Y"))
    s.add_argument("--mode", choices=["ground", "fly"], default="ground")
    s.add_argument("--max-legs", type=int, default=12)
    s.add_argument("--arrive-px", type=float, default=28.0)
    s.add_argument("--mount", action="store_true", help="Summon fast ground mount (~1.75x speed) during nav-goto and dismount on arrival")
    s.add_argument("--no-sprint", action="store_true")
    s.add_argument("--no-spam-f", action="store_true")
    s.add_argument("--clearance-weight", type=float, default=1.0, help="EDT clearance weighting factor (0 disables clearance bias)")
    s.add_argument("--trace-out", type=str, default=None, help="Export planned vs measured trajectory debug PNG + JSON")
    s.add_argument("--cache-dir", default=DEFAULT_CACHE_DIR)
    s.set_defaults(func=cmd_nav_goto)

    s = sub.add_parser("hunt-pois", help="Autonomous closed-loop minimap POI hunter (approach, flight climb, puzzle, facility, combat)")
    s.add_argument("--steps", type=int, default=12)
    s.add_argument("--max-dist", type=float, default=72.0)
    s.add_argument("--no-fly", action="store_true", help="Disable automatic 3D flight escalation when blocked by cliffs")
    s.add_argument("--idle-sec", type=float, default=0.0, help="When >0, wait for user physical idle and yield within ~30ms on takeover")
    s.add_argument("--snap-dir", default=None)
    s.set_defaults(func=cmd_hunt_pois)

    s = sub.add_parser("tab-scan", help="Press Tab sonar to reveal nearby explorable POIs and detect 3D floating markers")
    s.add_argument("--kinds", nargs="+", choices=["chest", "challenge", "wumi", "egg"], default=None)
    s.add_argument("--ocr", action="store_true", help="Also OCR meter distance below each marker (slower)")
    s.add_argument("--wait", type=float, default=0.65)
    s.add_argument("--no-tab", action="store_true", help="Inspect current frame without pressing Tab first")
    s.set_defaults(func=cmd_tab_scan)

    s = sub.add_parser("tab-loot", help="Autonomous Tab-sonar 3D marker chaser (steers toward visible chests/Wumi, loots, fights mobs; never captures Kibo)")
    s.add_argument("--steps", type=int, default=8)
    s.add_argument("--kinds", nargs="+", choices=["chest", "challenge", "wumi", "egg"], default=None)
    s.add_argument("--max-turn", type=int, default=420)
    s.add_argument("--snap-dir", default=None)
    s.set_defaults(func=cmd_tab_loot)

    s = sub.add_parser("sweep-area", help="Multi-hop aerial sweeper combining fly-bearing + tab-loot + hunt-pois (never captures Kibo)")
    s.add_argument("--hops", type=int, default=4, help="Number of flight hops after sweeping current spot")
    s.add_argument("--hop-sec", type=float, default=4.5, help="Cruise seconds per aerial hop")
    s.add_argument("--climb", type=float, default=2.8, help="Vertical climb seconds per hop")
    s.add_argument("--bearings", nargs="+", type=float, default=None, help="Custom compass bearings sequence (deg)")
    s.add_argument("--tab-steps", type=int, default=8, help="Max tab-loot steps per stop")
    s.add_argument("--poi-steps", type=int, default=6, help="Max hunt-pois steps per stop")
    s.add_argument("--kinds", nargs="+", choices=["chest", "challenge", "wumi", "egg"], default=None)
    s.add_argument("--max-dist", type=float, default=74.0)
    s.set_defaults(func=cmd_sweep_area)
