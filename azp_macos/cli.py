"""AZP Web Cloud Game CLI for Azur Promilia (云·蓝色星原).

macOS port of JWhiteCat/azp-cli:
- Persistent local CDP bridge for a dedicated Chrome profile (127.0.0.1:19223)
- In-browser compressed canvas capture (~17ms/128KB scaled JPEG; ~6ms/158Hz ROI)
- Responsive Unity CanvasScaler anchor mapping for any Chrome viewport aspect ratio
- 2.5D A* world-map navmesh + online obstacle memory + minimap localization
- Template matching (`templates/`) + optional RapidOCR + anomaly auto-recovery
- Optional zero-PyTorch ONNX YOLO 3D detector + hybrid CV fallback & dataset tools
- Full open-world actions, Home Ranch harvest, reward claiming, minigames, & UID masking
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from PIL import Image

from . import (
    actions,
    cli_parsers,
    cloud,
    detector,
    input_ctl,
    isolated_chrome,
    minigames,
    nav,
    navmesh,
    ocr_tpl,
    vision,
    web_win,
)
from .bridge import (
    BRIDGE_PROTOCOL_VERSION,
    DEFAULT_BRIDGE_HOST,
    DEFAULT_BRIDGE_PORT,
    DEFAULT_URL_MATCH,
    EXISTING_BRIDGE_PORT,
    BridgeClient,
)
from .bridge_auth import _is_loopback_host
from .bridge_launcher import (
    EXISTING_BRIDGE_STARTUP_TIMEOUT,
    ISOLATED_BRIDGE_STARTUP_TIMEOUT,
    _bridge_client,
    _bridge_log_dir,
    _BridgeMismatch,
    _check_bridge,
    _client,
    _launch_cloud,
    _lock_uid,
    _start_bridge,
    _start_bridge_locked,
    file_lock,
)
from .cdp_ws import CDPError

__all__ = [
    "BRIDGE_PROTOCOL_VERSION",
    "BridgeClient",
    "DEFAULT_BRIDGE_HOST",
    "DEFAULT_BRIDGE_PORT",
    "DEFAULT_URL_MATCH",
    "EXISTING_BRIDGE_PORT",
    "EXISTING_BRIDGE_STARTUP_TIMEOUT",
    "ISOLATED_BRIDGE_STARTUP_TIMEOUT",
    "_BridgeMismatch",
    "_bridge_client",
    "_bridge_log_dir",
    "_check_bridge",
    "_client",
    "_is_loopback_host",
    "_launch_cloud",
    "_lock_uid",
    "_start_bridge",
    "_start_bridge_locked",
    "build_parser",
    "isolated_chrome",
    "main",
    "subprocess",
    "time",
]


def _out(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _load_frame_or_capture(args: argparse.Namespace) -> Image.Image:
    frame = getattr(args, "frame", None)
    if frame:
        return Image.open(frame).convert("RGB")
    img, _ = web_win.capture_canvas_pil(_client(args))
    return img


# ---------- Bridge & Web Cloud Session ----------


def cmd_bridge(args: argparse.Namespace) -> None:
    if args.bridge_action == "start":
        if args.browser == "isolated" and (args.ws_url or args.chrome_port is not None):
            raise ValueError("--chrome-port 和 --ws-url 用于 --browser existing。专用模式自动选择调试端口。")
        _out(_start_bridge(args, args.url_match, args.chrome_port or 9222, args.ws_url, args.foreground))
        return
    if args.bridge_action == "reattach":
        _out(_client(args).reattach(args.url_match))
        return
    client = _bridge_client(args)
    health = client.health()
    _check_bridge(args, health)
    if args.bridge_action == "stop":
        _out(client.shutdown())
    else:
        _out(health)


def cmd_cloud(args: argparse.Namespace) -> None:
    config = cloud.CloudConfig.from_env(url=args.cloud_url, width=args.cloud_width, height=args.cloud_height)
    client = _client(args) if args.cloud_cmd in ("status", "close") else _bridge_client(args)
    backend = cloud.CloudBackend(config, client)
    if args.cloud_cmd == "launch":
        _out(_launch_cloud(args, backend))
    elif args.cloud_cmd == "status":
        _out(backend.status())
    elif args.cloud_cmd == "close":
        _out(backend.close())
    else:
        _out(backend.build())


def cmd_farm_crystal(args: argparse.Namespace) -> int:
    from .crystal_session import ensure_game, is_official_game_url
    from .crystals import CrystalRun

    client = _bridge_client(args)
    ocr_tpl.get_ocr()  # Fail before starting a session if the recognition runtime is missing.
    config = cloud.CloudConfig.from_env(url=args.cloud_url, width=args.cloud_width, height=args.cloud_height)
    if not is_official_game_url(config.url):
        raise ValueError("farm-crystal 需要官服云游戏，请使用 --cloud-url manjuu。")

    def launch() -> None:
        state = _launch_cloud(args, cloud.CloudBackend(config, client))
        if not state.get("attached"):
            raise CDPError(state.get("setup") or "未能连接云游戏标签页。")

    # Serialize runs against the same bridge, including the reward confirmation.
    lock_path = Path(tempfile.gettempdir()) / f"azp-crystal-{_lock_uid()}-{args.bridge_port}.lock"
    with file_lock(lock_path, nonblocking=True, busy_message="这个桥接端口上已有结晶萃取任务在运行。"):
        if args.browser == "isolated":
            _start_bridge(args, config.url, config=config)
        else:
            try:
                bound = client.health()
            except CDPError:
                bound = {}
            if bound:
                _check_bridge(args, bound)
        ensure_game(client, launch)
        result = CrystalRun(client).run(progress=lambda message: print(message, file=sys.stderr, flush=True))
        _out(result)
        return 0 if result["ok"] else 1


def cmd_resize_window(args: argparse.Namespace) -> None:
    _out(web_win.resize_chrome_window(_client(args), viewport_w=args.width, viewport_h=args.height))


def cmd_keepalive(args: argparse.Namespace) -> None:
    _out(actions.keepalive(_client(args)))


def cmd_reconnect(args: argparse.Namespace) -> None:
    _out(actions.reconnect(_client(args), timeout=args.timeout))


# ---------- Inspection & Reconnaissance ----------


def cmd_status(args: argparse.Namespace) -> None:
    c = _client(args)
    web_state = web_win.get_web_state(c)
    if not web_state.get("canvas"):
        _out({"backend": "cloud", "web": web_state, "vision": None, "can_send_input": False})
        return
    img, geom = web_win.capture_canvas_np(c)
    cv = vision.analyze_frame(img, geom)
    home = vision.is_home_ranch(img, geom)
    poi_info = nav.detect_pois(img, geom) if cv["in_world_hud"] else None
    _out(
        {
            "backend": "cloud",
            "web": web_state,
            "vision": cv,
            "in_home_ranch": home,
            "minimap": poi_info,
            "can_send_input": bool(web_state.get("bridge", {}).get("attached") and web_state.get("canvas")),
        }
    )


def cmd_snap(args: argparse.Namespace) -> None:
    c = _client(args)
    t0 = time.perf_counter()
    fmt = "png" if args.out.lower().endswith(".png") else "jpeg"
    # Default compressed scale (0.67 ~1280px, ~17ms/128KB) unless --full, --roi, or explicit --scale
    cap_scale = 1.0 if (args.full or args.roi) else args.scale
    img, geom = web_win.capture_canvas_pil(c, fmt=fmt, quality=args.quality / 100.0, scale=cap_scale)
    roi = tuple(args.roi) if args.roi else None
    saved = web_win.save_snapshot(
        img,
        args.out,
        grid=args.grid,
        grid_step=args.grid_step,
        roi=roi,
        scale=1.0,
        quality=args.quality,
        ref_size=(geom.width, geom.height) if args.grid else None,
    )
    dt = (time.perf_counter() - t0) * 1000.0
    state = web_win.get_web_state(c)
    _out(
        {
            "saved": str(saved),
            "canvas_size": [geom.width, geom.height],
            "saved_size": [roi[2] - roi[0], roi[3] - roi[1]] if roi else list(img.size),
            "size_kb": round(saved.stat().st_size / 1024.0, 1),
            "capture_ms": round(dt, 1),
            "focused": state["physically_foreground"],
            "has_focus": state["has_focus"],
            "cursor_mode": state["canvas"]["cursor_mode"] if state.get("canvas") else None,
            "latency_ms": state["latency_ms"],
            "idle_sec": web_win.get_user_idle_sec(c),
        }
    )


def cmd_page_snap(args: argparse.Namespace) -> None:
    c = _client(args)
    fmt = "png" if args.out.lower().endswith(".png") else "jpeg"
    img = web_win.capture_page_pil(c, fmt=fmt, quality=args.quality)
    saved = web_win.save_snapshot(
        img,
        args.out,
        grid=args.grid,
        grid_step=args.grid_step,
        scale=1.0 if args.full else args.scale,
        quality=args.quality,
    )
    _out({"saved": str(saved), "size": [img.width, img.height], "size_kb": round(saved.stat().st_size / 1024.0, 1)})


def cmd_mask_uid(args: argparse.Namespace) -> None:
    color = tuple(args.color)
    if args.out and len(args.paths) != 1:
        raise SystemExit("--out can only be used with a single input path")
    results = [vision.mask_uid_image(p, out_path=args.out, color=color) for p in args.paths]
    _out({"ok": True, "count": len(results), "results": results})


def cmd_pois(args: argparse.Namespace) -> None:
    c = _client(args)
    img, geom = web_win.capture_canvas_np(c)
    _out(nav.detect_pois(img, geom))


def cmd_bg_test(args: argparse.Namespace) -> None:
    client = _client(args)
    if web_win.is_game_foreground(client):
        _out({"tested": False, "reason": "Put the game tab in the background first."})
        return
    before, _ = web_win.capture_canvas_np(client)
    movement = input_ctl.turn(client, 120)
    try:
        time.sleep(0.25)
        after, _ = web_win.capture_canvas_np(client)
    finally:
        input_ctl.turn(client, -120)
    _out({
        "tested": True,
        "backend": "cloud",
        "events_sent": movement["steps"],
        "frame_diff": round(vision.frame_diff(before, after), 2),
    })


def cmd_scan360(args: argparse.Namespace) -> None:
    c = _client(args)
    _out(
        actions.scan360(
            c,
            out_dir=args.out_dir,
            prefix=args.prefix,
            yaw_px_per_deg=args.yaw_step / 90.0 if args.yaw_step is not None else args.yaw_scale,
            scale=args.scale,
            quality=args.quality,
        )
    )


# ---------- Low-Level Controls ----------


def cmd_focus(args: argparse.Namespace) -> None:
    _out(web_win.focus_tab(_client(args)))


def cmd_key(args: argparse.Namespace) -> None:
    input_ctl.press_key(_client(args), args.key, hold=args.hold, repeat=args.repeat, interval=args.interval)
    _out({"key": args.key, "hold": args.hold, "repeat": args.repeat})


def cmd_hold(args: argparse.Namespace) -> None:
    input_ctl.hold_keys(_client(args), args.keys, args.sec)
    _out({"ok": True, "keys": args.keys, "sec": args.sec})


def cmd_type(args: argparse.Namespace) -> None:
    input_ctl.type_text(_client(args), args.text, char_delay=args.char_delay)
    _out({"ok": True, "length": len(args.text)})


def cmd_click(args: argparse.Namespace) -> None:
    client = _client(args)
    for _ in range(args.clicks):
        vx, vy = input_ctl.click(
            client, args.x, args.y, button=args.button, anchor=args.anchor,
            alt=args.alt, raw=args.raw, hold=args.hold,
        )
    _out({
        "clicked_ref": [args.x, args.y],
        "css": [round(vx, 1), round(vy, 1)],
        "button": args.button,
        "anchor": args.anchor,
        "raw": args.raw,
    })


def _find_text(args: argparse.Namespace) -> dict:
    query = args.text.strip().casefold()
    if not query:
        raise ValueError("Enter the text to search for.")
    res = ocr_tpl.ocr_roi(_load_frame_or_capture(args), roi=args.roi, min_score=args.min_score)
    matches = []
    for item in res["items"]:
        value = item["text"].strip().casefold()
        matched = value == query if args.exact else query in value
        if matched:
            matches.append(item)
    return {
        "ok": bool(matches),
        "query": args.text,
        "matches": matches,
        "count": len(matches),
        "elapsed_ms": res["elapsed_ms"],
    }


def cmd_find(args: argparse.Namespace) -> None:
    _out(_find_text(args))


def cmd_click_text(args: argparse.Namespace) -> None:
    # Preserve the local click-text TEXT contract for cloud lobby buttons.
    use_ocr = (
        args.ocr or args.frame or args.roi or args.exact
        or args.index or args.clicks != 1 or args.button != "left"
        or args.min_score != 0.48 or args.hold != 0.05
    )
    if not use_ocr:
        dom = input_ctl.click_dom_text(_client(args), args.text)
        if dom.get("clicked") or not ocr_tpl.is_ocr_available():
            _out(dom)
            return
    result = _find_text(args)
    if not 0 <= args.index < result["count"]:
        _out({**result, "ok": False, "clicked": False})
        return
    target = result["matches"][args.index]
    x, y = target["center"]
    # OCR boxes are in the stretched 1920x1080 frame, including on wider canvases.
    client = _client(args)
    for _ in range(args.clicks):
        input_ctl.click(client, x, y, anchor="stretch", button=args.button, hold=args.hold)
    _out({"ok": True, "matched": target, "clicked": [x, y]})


def cmd_drag(args: argparse.Namespace) -> None:
    input_ctl.drag(
        _client(args),
        args.x1,
        args.y1,
        args.x2,
        args.y2,
        duration=args.duration,
        steps=args.steps,
        button=args.button,
        anchor=args.anchor,
        raw=args.raw,
    )
    _out({"drag": [args.x1, args.y1, args.x2, args.y2], "duration": args.duration})


def cmd_scroll(args: argparse.Namespace) -> None:
    at = tuple(args.at) if args.at else None
    input_ctl.scroll(_client(args), args.delta, at=at, anchor=args.anchor, raw=args.raw)
    _out({"scroll": args.delta, "at": at})


def cmd_move(args: argparse.Namespace) -> None:
    _out(actions.move(_client(args), direction=args.dir, sec=args.sec, sprint=args.sprint, jump=args.jump, spam_f=args.spam_f))


def cmd_turn(args: argparse.Namespace) -> None:
    _out(input_ctl.turn(_client(args), dx=args.dx, dy=args.dy, steps=args.steps, step_ms=args.step_ms))


# ---------- High-Level Exploration, Home Ranch, Rewards & Minigames ----------


def cmd_mount(args: argparse.Namespace) -> None:
    _out(actions.mount(_client(args), select=args.select))


def cmd_exit_home(args: argparse.Namespace) -> None:
    _out(actions.exit_home_ranch(_client(args), timeout=args.timeout))


def cmd_home_harvest(args: argparse.Namespace) -> None:
    _out(actions.home_harvest(_client(args), return_to_world=not args.stay, timeout=args.timeout))


def cmd_interact(args: argparse.Namespace) -> None:
    _out(actions.interact(_client(args), taps=args.taps, interval=args.interval))


def cmd_goto_bearing(args: argparse.Namespace) -> None:
    _out(
        nav.goto_bearing(
            _client(args),
            target_deg=args.deg,
            sec=args.sec,
            sprint=not args.no_sprint,
            spam_f=not args.no_spam_f,
            yaw_px_per_deg=args.yaw_scale,
        )
    )


def cmd_fly_bearing(args: argparse.Namespace) -> None:
    _out(nav.fly_to_bearing(
        _client(args), target_bearing=args.deg, fly_sec=args.sec,
        climb_sec=args.climb, boost=not args.no_boost, land=args.land,
    ))


def cmd_land(args: argparse.Namespace) -> None:
    _out(nav.safe_land(_client(args), max_sec=args.max_sec, dismount=not args.hover))


def cmd_hunt_pois(args: argparse.Namespace) -> None:
    _out(nav.hunt_pois(
        _client(args), steps=args.steps, max_dist=args.max_dist,
        allow_fly=not args.no_fly, idle_sec=args.idle_sec, snap_dir=args.snap_dir,
    ))


def cmd_world_map(args: argparse.Namespace) -> None:
    _out(actions.switch_world_zone(_client(args), zone=args.zone, map_open=args.map_open))


def cmd_teleport(args: argparse.Namespace) -> None:
    _out(
        actions.teleport(
            _client(args),
            x=args.x,
            y=args.y,
            map_open=args.map_open,
            timeout=args.timeout,
            raw=args.raw,
            anchor=args.anchor,
        )
    )


def cmd_kibo_puzzle(args: argparse.Namespace) -> None:
    _out(actions.kibo_puzzle(_client(args), element=args.element, wait=args.wait))


def cmd_solve_puzzle(args: argparse.Namespace) -> None:
    elems = [item for group in args.elements for item in group.split(",")] if args.elements else None
    _out(nav.solve_puzzle(_client(args), elements=elems, wait=args.wait))


def cmd_capture(args: argparse.Namespace) -> None:
    _out(actions.capture_kibo(_client(args), throws=args.throws, wait=args.wait))


def cmd_combat(args: argparse.Namespace) -> None:
    _out(actions.combat(
        _client(args), sec=args.sec, switch=not args.no_switch, early_exit=not args.no_early_exit,
        summon_kibo=not args.no_kibo,
    ))


def cmd_solve_zuzanka(args: argparse.Namespace) -> None:
    _out(minigames.solve_zuzanka(
        _client(args), max_drops=args.max_drops, lead=args.lead, settle=args.settle,
        tol=args.tol, target_x=args.target_x,
    ))


def cmd_solve_race(args: argparse.Namespace) -> None:
    _out(
        minigames.solve_race(
            _client(args),
            max_sec=args.max_sec,
            gain=args.gain,
            restart=args.restart,
            sprint=not args.no_sprint,
            model_path=args.model,
        )
    )


def cmd_solve_cabbage(args: argparse.Namespace) -> None:
    _out(minigames.solve_cabbage(_client(args), max_sec=args.max_sec, gain=args.gain, model_path=args.model))


def cmd_dialog(args: argparse.Namespace) -> None:
    _out(actions.dialog(_client(args), max_steps=args.max, interval=args.interval))


def cmd_dismiss(args: argparse.Namespace) -> None:
    _out(actions.dismiss(_client(args), clicks=args.clicks, interval=args.interval))


def cmd_claim_daily(args: argparse.Namespace) -> None:
    _out(actions.claim_daily(_client(args), tasks=args.tasks))


def cmd_claim_valley(args: argparse.Namespace) -> None:
    _out(actions.claim_valley(_client(args), clicks=args.clicks))


def cmd_claim_events(args: argparse.Namespace) -> None:
    _out(actions.claim_events(_client(args), clicks=args.clicks))


def cmd_claim_codex(args: argparse.Namespace) -> None:
    _out(actions.claim_codex(_client(args), clicks=args.clicks))


def cmd_claim_journal(args: argparse.Namespace) -> None:
    tabs = tuple(args.tabs) if args.tabs else ("home", "adventure", "companion", "trial")
    _out(actions.claim_journal(_client(args), tabs=tabs, clicks=args.clicks, claim_milestones=not args.no_milestones))


def cmd_build_facility(args: argparse.Namespace) -> None:
    _out(actions.build_facility(_client(args), wait=args.wait))


def cmd_explore(args: argparse.Namespace) -> None:
    _out(actions.explore(
        _client(args), steps=args.steps, step_sec=args.step_sec, snap_dir=args.snap_dir,
        yaw_px_per_deg=args.yaw_scale, require_unfocused=getattr(args, "require_unfocused", False),
        sprint=not getattr(args, "no_sprint", False), yaw_bias=getattr(args, "yaw_bias", 0),
    ))


def cmd_coop_explore(args: argparse.Namespace) -> None:
    _out(
        actions.coop_explore(
            _client(args),
            idle_sec=args.idle_sec,
            steps=args.steps,
            step_sec=args.step_sec,
            auto_exit_home=not args.no_exit_home,
            max_wait=args.max_wait,
            snap_dir=args.snap_dir,
        )
    )


# ---------- 2.5D A* Navmesh ----------


def cmd_nav_bake(args: argparse.Namespace) -> None:
    im = Image.open(args.map).convert("RGB")
    cmap = navmesh.CostMap25D.bake_from_image(
        im,
        name=args.name,
        cell_size=args.cell,
        source_image=args.map,
        px_per_sec=args.px_per_sec,
    )
    saved = cmap.save(cache_dir=args.cache_dir)
    if args.preview:
        cmap.render_debug_overlay(base_image=im, mode="ground", out_path=args.preview, show_clearance=args.show_clearance)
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
    cmap = navmesh.CostMap25D.load(args.name, cache_dir=args.cache_dir)
    plan = cmap.find_path(
        tuple(args.start), tuple(args.goal), mode=args.mode, smooth=not args.no_smooth,
        clearance_weight=args.clearance_weight, allow_push_through=not args.no_push_through,
    )
    if args.preview:
        base_im = Image.open(cmap.source_image) if (cmap.source_image and os.path.isfile(cmap.source_image)) else None
        cmap.render_debug_overlay(
            base_image=base_im, path_result=plan, mode=args.mode, out_path=args.preview,
            show_clearance=args.show_clearance,
        )
        plan["preview"] = args.preview
    _out(plan)


def cmd_nav_obstacle(args: argparse.Namespace) -> None:
    cmap = navmesh.CostMap25D.load(args.name, cache_dir=args.cache_dir)
    mem_path = os.path.join(args.cache_dir, f"{cmap.name}_memory.json")
    if args.op == "add":
        if args.xy is None:
            raise SystemExit("nav-obstacle add requires --xy X Y")
        rec = cmap.memory.record_obstacle(args.xy[0], args.xy[1], radius=args.radius, penalty=args.penalty, reason=args.reason)
        cmap.memory.save(mem_path)
        _out({"ok": True, "op": "add", "record": rec.__dict__, "total": len(cmap.memory.obstacles)})
    elif args.op == "portal":
        if args.xy is None or args.dst is None:
            raise SystemExit("nav-obstacle portal requires --xy X1 Y1 --dst X2 Y2")
        edge = cmap.memory.add_portal(args.xy[0], args.xy[1], args.dst[0], args.dst[1], action=args.action, cost=args.cost, label=args.reason)
        cmap.memory.save(mem_path)
        _out({"ok": True, "op": "portal", "edge": edge.__dict__, "total": len(cmap.memory.portals)})
    elif args.op == "nogo-add":
        if not args.poly or len(args.poly) < 6 or len(args.poly) % 2:
            raise ValueError("nogo-add requires at least three X Y pairs in --poly")
        points = list(zip(args.poly[::2], args.poly[1::2]))
        zone = cmap.memory.add_nogo(points, zone_id=args.id, mode=args.nogo_mode, label=args.reason)
        cmap.memory.save(mem_path)
        _out({"ok": True, "op": args.op, "zone": zone.__dict__, "total": len(cmap.memory.nogo_zones)})
    elif args.op == "nogo-del":
        if not args.id:
            raise ValueError("nogo-del requires --id ZONE_ID")
        removed = cmap.memory.remove_nogo(args.id)
        cmap.memory.save(mem_path)
        _out({"ok": bool(removed), "op": args.op, "id": args.id, "removed": removed, "total": len(cmap.memory.nogo_zones)})
    elif args.op == "reset-push-through":
        count = cmap.memory.reset_push_through()
        cmap.memory.save(mem_path)
        _out({"ok": True, "op": args.op, "reset_count": count, "total": len(cmap.memory.obstacles)})
    elif args.op == "clear":
        cmap.memory.clear()
        cmap.memory.save(mem_path)
        _out({"ok": True, "op": "clear"})
    else:
        _out({"ok": True, "op": "list", "memory": cmap.memory.to_dict()})


def cmd_nav_localize(args: argparse.Namespace) -> None:
    cmap = navmesh.CostMap25D.load(args.name, cache_dir=args.cache_dir)
    frame = _load_frame_or_capture(args)
    hint = (args.hint[0], args.hint[1]) if args.hint else None
    _out(cmap.localize_minimap(frame, hint_xy=hint, search_radius_px=args.radius))


def cmd_nav_goto(args: argparse.Namespace) -> None:
    cmap = navmesh.CostMap25D.load(args.name, cache_dir=args.cache_dir)
    start_xy = (args.start[0], args.start[1]) if args.start else None
    _out(
        navmesh.navigate_with_costmap(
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
            client=_client(args),
            trace_out=args.trace_out,
            clearance_weight=args.clearance_weight,
        )
    )


# ---------- Template Matching, RapidOCR, Anomaly Recovery & ONNX YOLO ----------


def cmd_ocr(args: argparse.Namespace) -> None:
    img = _load_frame_or_capture(args)
    roi = tuple(args.roi) if args.roi else None
    _out(ocr_tpl.ocr_roi(img, roi=roi, min_score=args.min_score))


def cmd_read_f(args: argparse.Namespace) -> None:
    _out(ocr_tpl.read_interact_prompt(_load_frame_or_capture(args)))


def cmd_hud_markers(args: argparse.Namespace) -> None:
    img = _load_frame_or_capture(args)
    kinds = args.kinds if args.kinds else ("chest", "challenge", "wumi", "egg")
    res = ocr_tpl.detect_floating_markers(img, kinds=kinds, use_ocr=not args.no_ocr, threshold=args.threshold)
    _out({"ok": True, "count": len(res), "markers": res})


def cmd_map_pois(args: argparse.Namespace) -> None:
    _out(ocr_tpl.detect_world_map_pois(_load_frame_or_capture(args), use_ocr=args.ocr))


def cmd_check_anomaly(args: argparse.Namespace) -> None:
    _out(ocr_tpl.detect_screen_anomaly(_load_frame_or_capture(args), use_ocr=not args.no_ocr))


def cmd_recover(args: argparse.Namespace) -> None:
    c = None if args.frame else _client(args)
    _out(ocr_tpl.recover_anomaly(client=c, auto_confirm_repair=args.auto_confirm, dry_run=args.dry_run, frame_path=args.frame))


def cmd_yolo_detect(args: argparse.Namespace) -> None:
    img = _load_frame_or_capture(args)
    det = detector.HybridDetector(model_path=args.model, conf_thres=args.conf)
    _out(det.detect(img, classes=args.classes, use_ocr=args.ocr))


def cmd_yolo_bench(args: argparse.Namespace) -> None:
    img = _load_frame_or_capture(args)
    if args.model and os.path.isfile(args.model) and detector.is_onnxruntime_available():
        yd = detector.YoloOnnxDetector(model_path=args.model, conf_thres=args.conf)
        _out(yd.benchmark(img, runs=args.runs))
        return
    det = detector.HybridDetector(model_path=args.model, conf_thres=args.conf)
    rgb = ocr_tpl._to_rgb_1080(img)
    times = []
    last_cnt = 0
    for _ in range(max(1, args.runs)):
        dets, ms = det.detect_rgb(rgb)
        times.append(ms)
        last_cnt = len(dets)
    _out(
        {
            "ok": True,
            "backend": det.backend_name,
            "model_found": False,
            "model_path": args.model,
            "ort_providers": detector.available_providers(),
            "runs": len(times),
            "avg_ms": round(sum(times) / len(times), 2),
            "est_fps": round(1000.0 / max(0.1, sum(times) / len(times)), 1),
            "last_count": last_cnt,
        }
    )


def cmd_yolo_init_dataset(args: argparse.Namespace) -> None:
    _out(
        detector.init_yolo_dataset(
            out_dir=args.out,
            snaps_dir=args.snaps,
            val_ratio=args.val_ratio,
            max_images=args.max_images,
            mask_uid=not args.no_mask_uid,
        )
    )


def cmd_yolo_prelabel(args: argparse.Namespace) -> None:
    _out(detector.prelabel_yolo_dataset(dataset_dir=args.dataset, min_score=args.min_score))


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
    results = []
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


# ---------- Argument Parser & Entrypoint ----------


def build_parser() -> argparse.ArgumentParser:
    handlers = {name: obj for name, obj in globals().items() if name.startswith("cmd_") and callable(obj)}
    return cli_parsers.build_parser(handlers)


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.browser not in ("isolated", "existing"):
            raise ValueError("AZP_BROWSER must be isolated or existing.")
        if args.bridge_port is None:
            args.bridge_port = DEFAULT_BRIDGE_PORT if args.browser == "isolated" else EXISTING_BRIDGE_PORT
        if args.backend == "pc":
            raise CDPError("The native PC client requires Windows. On macOS use --backend cloud.")
        if getattr(args, "clicks", 1) < 1:
            raise ValueError("--clicks must be at least 1")
        return args.func(args) or 0
    except CDPError as exc:
        _out({"ok": False, "error": str(exc)})
        return 2
    except Exception as exc:
        _out({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
