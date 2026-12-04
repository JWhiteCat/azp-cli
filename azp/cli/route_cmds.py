"""AzurAssistant-compatible route validation, atlas localization, and automated route execution CLI commands."""
from __future__ import annotations

import argparse
from typing import Dict, List

from .common import _load_frame_or_capture, _out


def cmd_route_validate(args: argparse.Namespace) -> None:
    from azp import route_schema

    catalog = None
    if args.assets_dir or not args.schema_only:
        try:
            catalog = route_schema.load_atlas_catalog(
                args.assets_dir,
                verify_hashes=args.verify_hashes,
                available_only=not args.require_all_indexes,
            )
        except FileNotFoundError:
            if args.assets_dir or args.verify_hashes:
                raise

    paths = route_schema.expand_route_paths(args.routes)
    results: List[Dict[str, object]] = []
    valid_count = 0
    for path in paths:
        try:
            route = route_schema.load_route_file(path, catalog, validate=True)
            valid_count += 1
            results.append({"ok": True, **route.to_summary()})
        except Exception as exc:
            results.append({"ok": False, "source_path": path, "error": str(exc)})

    _out(
        {
            "ok": valid_count == len(results) and len(results) > 0,
            "validated": valid_count,
            "total": len(results),
            "catalog_loaded": catalog is not None,
            "assets_dir": catalog.assets_dir if catalog is not None else None,
            "routes": results,
        }
    )


def cmd_route_locate(args: argparse.Namespace) -> None:
    from azp import route_atlas, route_schema

    catalog = route_schema.load_atlas_catalog(args.assets_dir, available_only=True)
    locator = route_atlas.RouteAtlasLocator(catalog)
    frame = _load_frame_or_capture(args)
    if args.local_map:
        res = locator.locate_local_map(frame, map_id=args.map_id, detect_player=not args.no_player)
        res = {k: v for k, v in res.items() if k != "transform"}
    else:
        hint = (args.hint[0], args.hint[1]) if args.hint else None
        res = locator.locate_minimap(
            frame,
            map_id=args.map_id,
            hint_xy=hint,
            search_radius=args.radius,
            allow_sift=args.sift,
        )
    _out(res)


def cmd_route_run(args: argparse.Namespace) -> None:
    from azp import route_runner, route_schema

    paths = route_schema.expand_route_paths(args.routes)
    if len(paths) == 1:
        res = route_runner.run_route(
            paths[0],
            assets_dir=args.assets_dir,
            pickup=args.pickup,
            allowlist=args.allowlist,
            start_index=args.start_index,
            end_index=args.end_index,
            no_teleport=args.no_teleport,
            arrive_px=args.arrive_px,
            dry_run=args.dry_run,
            idle_sec=args.idle_sec,
            skip_stuck_waypoints=args.skip_stuck,
        )
        _out(res)
        return

    runs: List[Dict[str, object]] = []
    all_ok = True
    for path in paths:
        res = route_runner.run_route(
            path,
            assets_dir=args.assets_dir,
            pickup=args.pickup,
            allowlist=args.allowlist,
            start_index=0,
            end_index=None,
            no_teleport=args.no_teleport,
            arrive_px=args.arrive_px,
            dry_run=args.dry_run,
            idle_sec=args.idle_sec,
            skip_stuck_waypoints=args.skip_stuck,
        )
        runs.append({"source_path": path, **res})
        if not res.get("ok"):
            all_ok = False
            if not args.continue_on_error:
                break
    _out({"ok": all_ok, "total": len(paths), "executed": len(runs), "runs": runs})


def register_parsers(sub: argparse._SubParsersAction) -> None:
    s = sub.add_parser(
        "route-validate",
        help="Validate AzurAssistant route JSON file(s) or directory against maps.json atlas catalog",
    )
    s.add_argument("routes", nargs="+", help="Route .json file(s) or directory")
    s.add_argument("--assets-dir", default=None, help="Navigation assets directory containing maps.json & *.bin (or set AZP_ROUTE_ASSETS_DIR)")
    s.add_argument("--verify-hashes", action="store_true", help="Verify SHA-256 hashes of atlas .bin indexes")
    s.add_argument("--require-all-indexes", action="store_true", help="Fail if any map index declared in maps.json is missing")
    s.add_argument("--schema-only", action="store_true", help="Validate JSON schema without requiring maps.json")
    s.set_defaults(func=cmd_route_validate)

    s = sub.add_parser(
        "route-locate",
        help="Locate current region map & atlas pixel coordinates (X, Y) + heading via AZTD/AZMF indexes",
    )
    s.add_argument("--assets-dir", default=None, help="Navigation assets directory containing maps.json & *.bin (or set AZP_ROUTE_ASSETS_DIR)")
    s.add_argument("--frame", default=None, help="Optional offline screenshot path (captures live window if omitted)")
    s.add_argument("--map-id", default=None, help="Restrict search to a specific map ID (e.g. 100000, 101000, 200000)")
    s.add_argument("--hint", nargs=2, type=float, default=None, metavar=("X", "Y"), help="Optional atlas coordinate hint")
    s.add_argument("--radius", type=float, default=240.0, help="Local search radius around --hint in atlas pixels")
    s.add_argument("--local-map", action="store_true", help="Register an open region map via AZMF SIFT instead of minimap AZTD")
    s.add_argument("--no-player", action="store_true", help="Skip player arrow detection in --local-map mode")
    s.add_argument("--sift", action="store_true", help="Enable AZMF SIFT fallback if minimap AZTD verification fails")
    s.set_defaults(func=cmd_route_locate)

    s = sub.add_parser(
        "route-run",
        help="Execute AzurAssistant route JSON file(s) or directory (auto-teleport, closed-loop travel, [F] pickup)",
    )
    s.add_argument("routes", nargs="+", help="Route .json file(s) or directory")
    s.add_argument("--assets-dir", default=None, help="Navigation assets directory containing maps.json & *.bin (or set AZP_ROUTE_ASSETS_DIR)")
    s.add_argument(
        "--pickup",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Force enable/disable [F] harvesting at waypoints (defaults to route autoPickup setting)",
    )
    s.add_argument("--allowlist", nargs="+", default=None, help="Optional item name keywords allowed for [F] pickup")
    s.add_argument("--start-index", type=int, default=0, help="0-based point index to resume from (single-route mode)")
    s.add_argument("--end-index", type=int, default=None, help="Exclusive point index to stop at (single-route mode)")
    s.add_argument("--no-teleport", action="store_true", help="Skip teleport steps and start walking immediately")
    s.add_argument("--arrive-px", type=float, default=None, help="Waypoint arrival radius in atlas pixels (default 4.5 PC / 6.0 cloud)")
    s.add_argument("--dry-run", action="store_true", help="Validate route and print planned steps without sending input")
    s.add_argument("--idle-sec", type=float, default=0.0, help="Wait for user idle and yield on physical input (PC mode)")
    s.add_argument("--skip-stuck", action="store_true", help="Skip unreachable stuck waypoints and advance to next waypoint/teleport")
    s.add_argument("--continue-on-error", action="store_true", help="Continue remaining routes when executing a directory")
    s.set_defaults(func=cmd_route_run)


__all__ = [
    "cmd_route_locate",
    "cmd_route_run",
    "cmd_route_validate",
    "register_parsers",
]
