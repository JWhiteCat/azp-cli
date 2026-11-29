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
import ipaddress
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from PIL import Image

from . import actions, cloud, detector, input_ctl, isolated_chrome, minigames, nav, navmesh, ocr_tpl, vision, web_win
from .bridge import (
    BRIDGE_PROTOCOL_VERSION,
    DEFAULT_BRIDGE_HOST,
    DEFAULT_BRIDGE_PORT,
    DEFAULT_URL_MATCH,
    EXISTING_BRIDGE_PORT,
    BridgeClient,
)
from .cdp_ws import CDPError

ISOLATED_BRIDGE_STARTUP_TIMEOUT = 15.0
EXISTING_BRIDGE_STARTUP_TIMEOUT = 300.0


def _out(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _is_loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _lock_uid() -> int:
    getuid = getattr(os, "getuid", None)
    return getuid() if getuid is not None else 0


def _bridge_log_dir() -> Path:
    return Path(tempfile.gettempdir()) if os.name == "nt" else Path("/tmp")


def _bridge_client(args: argparse.Namespace) -> BridgeClient:
    if args.backend != "cloud":
        raise ValueError(f"{args.cmd} requires the Chrome cloud backend. Use --backend cloud.")
    if not _is_loopback_host(args.bridge_host):
        raise ValueError("桥接地址必须是本机回环地址（如 127.0.0.1 或 localhost）。")
    return BridgeClient(host=args.bridge_host, port=args.bridge_port)


class _BridgeMismatch(CDPError):
    """A different browser owns the selected bridge port."""


def _check_bridge(args: argparse.Namespace, health: dict) -> None:
    # Daemons from before browser isolation only support existing sessions.
    if health.get("browser_mode", "existing") != args.browser:
        raise _BridgeMismatch(f"端口 {args.bridge_port} 上的桥接属于另一种浏览器模式，请检查 --bridge-port。")
    if args.browser == "isolated" and health.get("browser_profile") != str(isolated_chrome.profile_path()):
        raise _BridgeMismatch("此桥接使用了其他浏览器数据目录，请检查端口和专用目录。")


def _client(args: argparse.Namespace) -> BridgeClient:
    client = _bridge_client(args)
    health = client.health()
    _check_bridge(args, health)
    if args.browser == "isolated":
        endpoint = isolated_chrome.find_browser_ws()
        if not endpoint or endpoint != health.get("ws_url"):
            raise CDPError("专用 Chrome 已退出或重启，请运行 cloud launch 重新连接。")
    return client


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


def _start_bridge(args: argparse.Namespace, url_match: str, chrome_port: int = 9222,
                  ws_url: Optional[str] = None, foreground: bool = False,
                  config: Optional[cloud.CloudConfig] = None) -> dict:
    try:
        import fcntl
    except ImportError:
        fcntl = None

    lock_path = Path(tempfile.gettempdir()) / f"azp-bridge-start-{_lock_uid()}-{args.bridge_port}.lock"
    with lock_path.open("a") as lock:
        if fcntl is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        result, process = _start_bridge_locked(args, url_match, chrome_port, ws_url, foreground, config)
    # The startup lock covers a ready daemon. A foreground caller can then wait
    # for that daemon without preventing other commands from reusing it.
    if process is not None:
        returncode = process.wait()
        if returncode:
            raise subprocess.CalledProcessError(returncode, process.args)
        return {"stopped": True}
    return result


def _start_bridge_locked(args: argparse.Namespace, url_match: str, chrome_port: int,
                         ws_url: Optional[str], foreground: bool,
                         config: Optional[cloud.CloudConfig]) -> tuple[dict, Optional[subprocess.Popen]]:
    client = _bridge_client(args)
    try:
        h = client.health()
    except CDPError:
        h = {}
    if h:
        _check_bridge(args, h)
    if args.browser == "isolated":
        config = config or cloud.CloudConfig.from_env(url=args.cloud_url)
        ws_url = isolated_chrome.ensure_browser(initial_url=config.url, browser_app=config.browser_app)
    if (h.get("ok") and h.get("protocol_version", 1) >= BRIDGE_PROTOCOL_VERSION
            and (ws_url is None or h.get("ws_url") == ws_url)):
        return {"already_running": True, **h}, None
    if h:
        # Restart the old local daemon on explicit launch. The game tab and Chrome login survive.
        if h.get("ok"):
            ws_url = ws_url or h.get("ws_url")
        client.shutdown()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                client.health()
            except CDPError:
                break
            time.sleep(0.1)
        else:
            raise CDPError("The previous bridge has not stopped yet. Retry bridge start.")
    cmd = [
        sys.executable,
        "-m",
        "azp_macos.bridge",
        "--browser",
        args.browser,
        "--host",
        args.bridge_host,
        "--port",
        str(args.bridge_port),
        "--chrome-port",
        str(chrome_port),
        "--url-match",
        url_match,
    ]
    if ws_url:
        cmd.extend(["--ws-url", ws_url])
    startup_timeout = (
        EXISTING_BRIDGE_STARTUP_TIMEOUT if args.browser == "existing" else ISOLATED_BRIDGE_STARTUP_TIMEOUT
    )
    if args.browser == "existing":
        print(
            f"[azp-bridge] Waiting up to {int(startup_timeout)}s for Chrome remote debugging approval. "
            "Approve the prompt in Chrome if shown.",
            file=sys.stderr,
            flush=True,
        )
    log_name = "azp_cdp_bridge" if args.bridge_port == EXISTING_BRIDGE_PORT else f"azp_cdp_bridge_{args.bridge_port}"
    log_path = _bridge_log_dir() / f"{log_name}.log"
    if foreground:
        proc = subprocess.Popen(
            cmd,
            stdout=None,
            stderr=None,
            start_new_session=False,
            cwd=str(Path(__file__).resolve().parents[1]),
        )
    else:
        with log_path.open("ab") as logf:
            proc = subprocess.Popen(
                cmd,
                stdout=logf,
                stderr=logf,
                start_new_session=True,
                cwd=str(Path(__file__).resolve().parents[1]),
            )
    keep_proc = False
    try:
        deadline = time.monotonic() + startup_timeout
        while time.monotonic() < deadline:
            time.sleep(0.25)
            try:
                h = client.health()
            except CDPError:
                if proc.poll() is not None:
                    break
                continue
            _check_bridge(args, h)
            if h.get("ok") and (ws_url is None or ws_url == h.get("ws_url")):
                if h.get("pid") != proc.pid:
                    raise CDPError(f"Another process acquired bridge port {args.bridge_port} during startup.")
                keep_proc = True
                return {"started": True, "log": str(log_path), **h}, proc if foreground else None
        if foreground and proc.poll() is None:
            # Never prematurely kill a live foreground daemon; let _start_bridge wait on it.
            keep_proc = True
            return {"started": False, "foreground": True, "log": str(log_path)}, proc
        raise CDPError(f"Bridge did not connect within {int(startup_timeout)}s. Inspect {log_path}")
    finally:
        # Only this caller's child is cleaned up after a failed start.
        if not keep_proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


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


def _launch_cloud(args: argparse.Namespace, backend: cloud.CloudBackend) -> dict:
    if args.browser == "isolated":
        _start_bridge(args, backend.config.url, config=backend.config)
        return backend.launch()
    try:
        _start_bridge(args, backend.config.url)
    except _BridgeMismatch:
        raise
    except CDPError:
        # A cold Chrome profile may still need the user's debugging permission.
        pass
    state = backend.launch(existing_browser=True)
    if state.get("launched") and state.get("attached") is False:
        try:
            _start_bridge(args, backend.config.url)
        except CDPError:
            return state
        state = backend.launch(existing_browser=True)
    return state


def cmd_farm_crystal(args: argparse.Namespace) -> int:
    try:
        import fcntl
    except ImportError:
        fcntl = None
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
    with lock_path.open("a") as lock:
        if fcntl is not None:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("这个桥接端口上已有结晶萃取任务在运行。") from exc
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
    _out({"tested": True, "backend": "cloud", "events_sent": movement["steps"],
          "frame_diff": round(vision.frame_diff(before, after), 2)})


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
        vx, vy = input_ctl.click(client, args.x, args.y, button=args.button, anchor=args.anchor,
                                 alt=args.alt, raw=args.raw, hold=args.hold)
    _out({"clicked_ref": [args.x, args.y], "css": [round(vx, 1), round(vy, 1)], "button": args.button, "anchor": args.anchor, "raw": args.raw})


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
    return {"ok": bool(matches), "query": args.text, "matches": matches, "count": len(matches),
            "elapsed_ms": res["elapsed_ms"]}


def cmd_find(args: argparse.Namespace) -> None:
    _out(_find_text(args))


def cmd_click_text(args: argparse.Namespace) -> None:
    # Preserve the local click-text TEXT contract for cloud lobby buttons.
    use_ocr = (args.ocr or args.frame or args.roi or args.exact
               or args.index or args.clicks != 1 or args.button != "left"
               or args.min_score != 0.48 or args.hold != 0.05)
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
    _out(nav.fly_to_bearing(_client(args), target_bearing=args.deg, fly_sec=args.sec,
                            climb_sec=args.climb, boost=not args.no_boost, land=args.land))


def cmd_land(args: argparse.Namespace) -> None:
    _out(nav.safe_land(_client(args), max_sec=args.max_sec, dismount=not args.hover))


def cmd_hunt_pois(args: argparse.Namespace) -> None:
    _out(nav.hunt_pois(_client(args), steps=args.steps, max_dist=args.max_dist,
                      allow_fly=not args.no_fly, idle_sec=args.idle_sec, snap_dir=args.snap_dir))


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
    _out(actions.combat(_client(args), sec=args.sec, switch=not args.no_switch, early_exit=not args.no_early_exit,
                        summon_kibo=not args.no_kibo))


def cmd_solve_zuzanka(args: argparse.Namespace) -> None:
    _out(minigames.solve_zuzanka(_client(args), max_drops=args.max_drops, lead=args.lead, settle=args.settle, tol=args.tol, target_x=args.target_x))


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
    _out(actions.explore(_client(args), steps=args.steps, step_sec=args.step_sec, snap_dir=args.snap_dir,
                         yaw_px_per_deg=args.yaw_scale, require_unfocused=getattr(args, "require_unfocused", False),
                         sprint=not getattr(args, "no_sprint", False), yaw_bias=getattr(args, "yaw_bias", 0)))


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
    plan = cmap.find_path(tuple(args.start), tuple(args.goal), mode=args.mode, smooth=not args.no_smooth,
                          clearance_weight=args.clearance_weight, allow_push_through=not args.no_push_through)
    if args.preview:
        base_im = Image.open(cmap.source_image) if (cmap.source_image and os.path.isfile(cmap.source_image)) else None
        cmap.render_debug_overlay(base_image=base_im, path_result=plan, mode=args.mode, out_path=args.preview,
                                  show_clearance=args.show_clearance)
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


# ---------- Argument Parser ----------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="azp.py", description="Azur Promilia automation for macOS (Chrome CDP)")
    p.add_argument("--bridge-host", default=DEFAULT_BRIDGE_HOST)
    p.add_argument("--bridge-port", type=int, help="Local bridge port (isolated: 19223, existing: 19222)")
    p.add_argument("--browser", choices=("isolated", "existing"), default=os.environ.get("AZP_BROWSER", "isolated"),
                   help="Use AZP's dedicated Chrome profile (default) or attach to your existing browser")
    p.add_argument("--backend", type=cloud.normalize_backend_name, choices=["cloud", "pc"],
                   default=os.environ.get("AZP_BACKEND", "cloud"),
                   help="cloud (default, also cloud_web/cloudweb). pc requires Windows.")
    p.add_argument("--cloud-url", help="Cloud URL or preset (manjuu, manjuu-alt, 163)")
    p.add_argument("--cloud-width", type=int, help="Cloud viewport width on launch")
    p.add_argument("--cloud-height", type=int, help="Cloud viewport height on launch")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("cloud", help="Manage the game tab in macOS Chrome")
    lifecycle = sp.add_subparsers(dest="cloud_cmd", required=True)
    launch = lifecycle.add_parser("launch", help="Open or attach the game and set the viewport")
    launch.add_argument("--url", dest="cloud_url", default=argparse.SUPPRESS)
    launch.add_argument("--width", dest="cloud_width", type=int, default=argparse.SUPPRESS)
    launch.add_argument("--height", dest="cloud_height", type=int, default=argparse.SUPPRESS)
    lifecycle.add_parser("status", help="Inspect the current cloud session")
    lifecycle.add_parser("close", help="Close the attached game tab")
    lifecycle.add_parser("build", help="Show the Chrome runtime used on macOS")
    sp.set_defaults(func=cmd_cloud)


    # Bridge & Web Cloud Session
    sp = sub.add_parser("bridge", help="Manage persistent local CDP bridge daemon")
    sp.add_argument("bridge_action", choices=["start", "stop", "status", "reattach"])
    sp.add_argument("--chrome-port", type=int, help="Existing browser's debugging port (default 9222)")
    sp.add_argument("--ws-url", default=None)
    sp.add_argument("--url-match", default=DEFAULT_URL_MATCH)
    sp.add_argument("--foreground", action="store_true")
    sp.set_defaults(func=cmd_bridge)

    sp = sub.add_parser("resize-window", help="Resize Chrome window to target viewport (e.g. 1280 720 for 16:9)")
    sp.add_argument("width", type=int, nargs="?", default=1280)
    sp.add_argument("height", type=int, nargs="?", default=720)
    sp.set_defaults(func=cmd_resize_window)

    sp = sub.add_parser("keepalive", help="Send tiny zero-drift wiggle to prevent WellLink AFK disconnect (code=1020)")
    sp.set_defaults(func=cmd_keepalive)

    sp = sub.add_parser("reconnect", help="Recover from WellLink code=1020 / cloud lobby back to open-world HUD")
    sp.add_argument("--timeout", type=float, default=75.0)
    sp.set_defaults(func=cmd_reconnect)

    # Inspection
    sp = sub.add_parser("status", help="Inspect bridge, canvas geometry, cursor mode, latency, HUD, Home Ranch, minimap & red_dots")
    sp.set_defaults(func=cmd_status)

    for snap_name in ("snap", "bg-snap"):
        sp = sub.add_parser(snap_name, help="Capture pure <canvas> game frame (default compressed 0.67x JPEG ~17ms/128KB)")
        sp.add_argument("--out", required=True)
        sp.add_argument("--grid", action="store_true")
        sp.add_argument("--grid-step", type=int, default=160)
        sp.add_argument("--roi", nargs=4, type=int, metavar=("X1", "Y1", "X2", "Y2"))
        sp.add_argument("--scale", type=float, default=web_win.DEFAULT_SNAP_SCALE)
        sp.add_argument("--quality", type=int, default=int(web_win.DEFAULT_SNAP_QUALITY * 100))
        sp.add_argument("--full", action="store_true", help="Capture at full native canvas resolution (scale=1.0)")
        sp.set_defaults(func=cmd_snap)

    sp = sub.add_parser("page-snap", help="Capture full Chrome viewport including web DOM overlays")
    sp.add_argument("--out", required=True)
    sp.add_argument("--grid", action="store_true")
    sp.add_argument("--grid-step", type=int, default=160)
    sp.add_argument("--scale", type=float, default=web_win.DEFAULT_SNAP_SCALE)
    sp.add_argument("--quality", type=int, default=int(web_win.DEFAULT_SNAP_QUALITY * 100))
    sp.add_argument("--full", action="store_true")
    sp.set_defaults(func=cmd_page_snap)

    sp = sub.add_parser("mask-uid", help="Solid opaque mask over bottom-left UID region before committing screenshots")
    sp.add_argument("paths", nargs="+")
    sp.add_argument("--out", default=None)
    sp.add_argument("--color", nargs=3, type=int, default=list(vision.DEFAULT_UID_MASK_COLOR))
    sp.set_defaults(func=cmd_mask_uid)

    sp = sub.add_parser("pois", help="Detect player camera compass heading (0=N) and minimap POI bearings")
    sp.set_defaults(func=cmd_pois)

    sp = sub.add_parser("bg-test", help="Probe CDP camera input in a background game tab and restore the view")
    sp.set_defaults(func=cmd_bg_test)

    sp = sub.add_parser("scan360", help="4-direction 360-degree panoramic scout (compressed JPEG)")
    sp.add_argument("--out-dir", default="snaps/scout")
    sp.add_argument("--prefix", default="s")
    sp.add_argument("--yaw-scale", type=float, default=nav.DEFAULT_YAW_PX_PER_DEG)
    sp.add_argument("--yaw-step", type=float, help="Override the relative mouse delta per quarter turn")
    sp.add_argument("--scale", type=float, default=web_win.DEFAULT_SNAP_SCALE)
    sp.add_argument("--quality", type=int, default=int(web_win.DEFAULT_SNAP_QUALITY * 100))
    sp.set_defaults(func=cmd_scan360)

    # Low-level controls
    sp = sub.add_parser("focus", help="Bring cloud game tab to front inside Chrome")
    sp.set_defaults(func=cmd_focus)

    sp = sub.add_parser("key", help="Send keyboard key press via CDP Input.dispatchKeyEvent")
    sp.add_argument("key")
    sp.add_argument("--hold", type=float, default=0.06)
    sp.add_argument("--repeat", type=int, default=1)
    sp.add_argument("--interval", type=float, default=0.08)
    sp.set_defaults(func=cmd_key)

    sp = sub.add_parser("click", help="Click canonical 1920x1080 (or --raw canvas) coordinates")
    sp.add_argument("x", type=float)
    sp.add_argument("y", type=float)
    sp.add_argument("--button", default="left", choices=["left", "right", "middle"])
    sp.add_argument("--anchor", default="auto", choices=["auto", "tl", "tc", "tr", "ml", "center", "mr", "bl", "bc", "br", "stretch"])
    sp.add_argument("--alt", action="store_true")
    sp.add_argument("--raw", action="store_true")
    sp.add_argument("--hold", type=float, default=0.05)
    sp.add_argument("--clicks", type=int, default=1)
    sp.set_defaults(func=cmd_click)

    sp = sub.add_parser("hold", help="Hold one or more keys simultaneously for a duration")
    sp.add_argument("keys", nargs="+", help="One or more keys to hold (e.g. w shift)")
    sp.add_argument("--sec", type=float, default=1.0)
    sp.set_defaults(func=cmd_hold)

    sp = sub.add_parser("type", help="Type text into Chrome cloud game (Unicode supported)")
    sp.add_argument("text")
    sp.add_argument("--char-delay", type=float, default=0.005)
    sp.set_defaults(func=cmd_type)

    sp = sub.add_parser("find", help="Find text on screen via RapidOCR and return 1920x1080 boxes/centers")
    sp.add_argument("text", help="Substring (or exact text with --exact) to search for")
    sp.add_argument("--frame", default=None, help="Optional offline screenshot path")
    sp.add_argument("--roi", nargs=4, type=int, default=None, metavar=("X1", "Y1", "X2", "Y2"))
    sp.add_argument("--min-score", type=float, default=0.48)
    sp.add_argument("--exact", action="store_true")
    sp.set_defaults(func=cmd_find)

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
    sp.set_defaults(func=cmd_click_text)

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
    sp.set_defaults(func=cmd_drag)

    sp = sub.add_parser("scroll", help="Send mouse wheel scroll (+up / -down)")
    sp.add_argument("delta", type=int)
    sp.add_argument("--at", nargs=2, type=float, metavar=("X", "Y"))
    sp.add_argument("--anchor", default="center")
    sp.add_argument("--raw", action="store_true")
    sp.set_defaults(func=cmd_scroll)

    sp = sub.add_parser("move", help="Directional movement (w/a/s/d) with optional sprint/jump/F")
    sp.add_argument("--dir", default="w")
    sp.add_argument("--sec", type=float, default=1.5)
    sp.add_argument("--sprint", action="store_true")
    sp.add_argument("--jump", action="store_true")
    sp.add_argument("--spam-f", action="store_true")
    sp.set_defaults(func=cmd_move)

    sp = sub.add_parser("walk", help="Walk character via WASD (alias of move without sprint)")
    sp.add_argument("--dir", default="w", help="Any combination of w/a/s/d")
    sp.add_argument("--sec", type=float, default=2.0)
    sp.add_argument("--jump", action="store_true")
    sp.add_argument("--spam-f", action="store_true")
    sp.set_defaults(func=cmd_move, sprint=False)

    sp = sub.add_parser("run", help="Sprint character via WASD + Shift (alias of move --sprint)")
    sp.add_argument("--dir", default="w", help="Any combination of w/a/s/d")
    sp.add_argument("--sec", type=float, default=2.0)
    sp.add_argument("--jump", action="store_true")
    sp.add_argument("--spam-f", action="store_true")
    sp.set_defaults(func=cmd_move, sprint=True)

    sp = sub.add_parser("turn", help="Relative 3D mouse camera rotation (works in background!)")
    sp.add_argument("--dx", type=float, required=True)
    sp.add_argument("--dy", type=float, default=0.0)
    sp.add_argument("--steps", type=int, default=None)
    sp.add_argument("--step-ms", type=int, default=16)
    sp.set_defaults(func=cmd_turn)

    # High-level actions, Home Ranch & Rewards
    sp = sub.add_parser("mount", help="Toggle Kibo mount (T) or explicitly pick bird/wolf via hold-T wheel")
    sp.add_argument("--select", choices=["bird", "wolf"], default=None)
    sp.set_defaults(func=cmd_mount)

    sp = sub.add_parser("exit-home", help="Exit 星临者的家园 (H -> 确认 -> wait for open-world HUD)")
    sp.add_argument("--timeout", type=float, default=25.0)
    sp.set_defaults(func=cmd_exit_home)

    sp = sub.add_parser("home-harvest", help="Enter Home Ranch (H), one-click harvest 建筑管理 -> 一键收取, and return")
    sp.add_argument("--stay", action="store_true")
    sp.add_argument("--timeout", type=float, default=25.0)
    sp.set_defaults(func=cmd_home_harvest)

    sp = sub.add_parser("interact", help="Rapid F tapping for chests, teleporters, pickups")
    sp.add_argument("--taps", type=int, default=5)
    sp.add_argument("--interval", type=float, default=0.18)
    sp.set_defaults(func=cmd_interact)

    sp = sub.add_parser("goto-bearing", help="Align to compass bearing and sprint forward")
    sp.add_argument("deg", type=float)
    sp.add_argument("--sec", type=float, default=2.4)
    sp.add_argument("--no-sprint", action="store_true")
    sp.add_argument("--no-spam-f", action="store_true")
    sp.add_argument("--yaw-scale", type=float, default=nav.DEFAULT_YAW_PX_PER_DEG)
    sp.set_defaults(func=cmd_goto_bearing)

    sp = sub.add_parser("fly-bearing", help="3D flight navigation: mount (T), climb (Space), align compass, cruise, and optional safe Ctrl landing")
    sp.add_argument("deg", type=float)
    sp.add_argument("--sec", type=float, default=2.4)
    sp.add_argument("--climb", type=float, default=2.5, help="Initial vertical Space climb duration (sec)")
    sp.add_argument("--no-boost", action="store_true", help="Cruise without Shift speed boost for short precision hops")
    sp.add_argument("--land", action="store_true", help="Safely descend with Ctrl until ground touchdown and dismount (T)")
    sp.set_defaults(func=cmd_fly_bearing)

    sp = sub.add_parser("land", help="Safely descend from flight with Ctrl until touchdown and dismount (T) after touchdown")
    sp.add_argument("--max-sec", type=float, default=6.5)
    sp.add_argument("--hover", action="store_true", help="Descend to ground without dismounting")
    sp.set_defaults(func=cmd_land)

    sp = sub.add_parser("hunt-pois", help="Autonomous closed-loop minimap POI hunter (approach, flight climb, puzzle, facility, combat)")
    sp.add_argument("--steps", type=int, default=12)
    sp.add_argument("--max-dist", type=float, default=72.0)
    sp.add_argument("--no-fly", action="store_true", help="Disable automatic 3D flight escalation when blocked by cliffs")
    sp.add_argument("--idle-sec", type=float, default=0.0, help="When >0, yield on user activity")
    sp.add_argument("--snap-dir", default=None)
    sp.set_defaults(func=cmd_hunt_pois)

    sp = sub.add_parser("world-map", help="Open 世界地图 and enter target region (charlulu / sprout_valley)")
    sp.add_argument("zone", choices=["charlulu", "sprout_valley"])
    sp.add_argument("--map-open", action="store_true")
    sp.set_defaults(func=cmd_world_map)

    sp = sub.add_parser("teleport", help="Click map waypoint (with zoom-bar guard) -> 传送 -> wait for HUD")
    sp.add_argument("x", type=float)
    sp.add_argument("y", type=float)
    sp.add_argument("--map-open", action="store_true")
    sp.add_argument("--timeout", type=float, default=18.0)
    sp.add_argument("--anchor", default="center")
    sp.add_argument("--raw", action="store_true")
    sp.set_defaults(func=cmd_teleport)

    sp = sub.add_parser("kibo-puzzle", help="Hold Q wheel and cast specific element")
    sp.add_argument("element", choices=["fire", "earth", "grass", "ice", "water", "thunder", "light"])
    sp.add_argument("--wait", type=float, default=2.8)
    sp.set_defaults(func=cmd_kibo_puzzle)

    sp = sub.add_parser("solve-puzzle", help="Auto-cycle Kibo puzzle elements until Q glow clears")
    sp.add_argument("--elements", nargs="+", help="Elements separated by spaces or commas")
    sp.add_argument("--wait", type=float, default=2.6)
    sp.set_defaults(func=cmd_solve_puzzle)

    sp = sub.add_parser("capture", help="Star-Bond Kibo capture (G -> LMB -> wait -> G)")
    sp.add_argument("--throws", type=int, default=1)
    sp.add_argument("--wait", type=float, default=3.5)
    sp.set_defaults(func=cmd_capture)

    sp = sub.add_parser("combat", help="Active combat combo + post-loot")
    sp.add_argument("--sec", type=float, default=6.0)
    sp.add_argument("--no-switch", action="store_true")
    sp.add_argument("--no-early-exit", action="store_true")
    sp.add_argument("--no-kibo", action="store_true")
    sp.set_defaults(func=cmd_combat)

    sp = sub.add_parser("solve-zuzanka", help="~150Hz canvas ROI CV solver for 搭建祖赞卡之梯")
    sp.add_argument("--max-drops", type=int, default=12)
    sp.add_argument("--lead", type=float, default=0.23)
    sp.add_argument("--settle", type=float, default=2.15)
    sp.add_argument("--tol", type=float, default=12.0)
    sp.add_argument("--target-x", type=float, default=960.0)
    sp.set_defaults(func=cmd_solve_zuzanka)

    sp = sub.add_parser("solve-race", help="~25Hz canvas ROI steering solver for 坐骑挑战 (ONNX YOLO or anti-crystal CV)")
    sp.add_argument("--max-sec", type=float, default=65.0)
    sp.add_argument("--gain", type=float, default=0.35)
    sp.add_argument("--restart", action="store_true")
    sp.add_argument("--no-sprint", action="store_true")
    sp.add_argument("--model", default=None)
    sp.set_defaults(func=cmd_solve_race)

    sp = sub.add_parser("solve-cabbage", help="~25Hz canvas ROI seed chaser for 变身菜鸡 (R-sonar + Space/Ctrl)")
    sp.add_argument("--max-sec", type=float, default=48.0)
    sp.add_argument("--gain", type=float, default=0.34)
    sp.add_argument("--model", default=None)
    sp.set_defaults(func=cmd_solve_cabbage)

    sp = sub.add_parser("dialog", help="Advance dialogue/cutscenes until open-world HUD returns")
    sp.add_argument("--max", type=int, default=20)
    sp.add_argument("--interval", type=float, default=0.45)
    sp.set_defaults(func=cmd_dialog)

    sp = sub.add_parser("dismiss", help="Dismiss full-screen reward popups (960, 920)")
    sp.add_argument("--clicks", type=int, default=2)
    sp.add_argument("--interval", type=float, default=0.35)
    sp.set_defaults(func=cmd_dismiss)

    sp = sub.add_parser("farm-crystal", help="用现有体力刷结晶萃取并核对结算余额（官服 Chrome）")
    sp.set_defaults(func=cmd_farm_crystal)

    sp = sub.add_parser("claim-daily", help="Auto-claim F5 Daily Activity + F2 Travelogue BP")
    sp.add_argument("--tasks", type=int, default=4)
    sp.set_defaults(func=cmd_claim_daily)

    sp = sub.add_parser("claim-valley", help="Auto-claim M -> 探索度 -> 山谷秘藏 milestone rewards")
    sp.add_argument("--clicks", type=int, default=2)
    sp.set_defaults(func=cmd_claim_valley)

    sp = sub.add_parser("claim-events", help="Safely claim F1 星临旅记 event rewards")
    sp.add_argument("--clicks", type=int, default=2)
    sp.set_defaults(func=cmd_claim_events)

    sp = sub.add_parser("claim-codex", help="Claim Esc -> 星临图志 -> 调查奖励 star-level Codex rewards")
    sp.add_argument("--clicks", type=int, default=3)
    sp.set_defaults(func=cmd_claim_codex)

    sp = sub.add_parser("claim-journal", help="Claim Y (星之旅录) completed tasks across tabs + milestone orbs")
    sp.add_argument("--tabs", nargs="*", default=None)
    sp.add_argument("--clicks", type=int, default=2)
    sp.add_argument("--no-milestones", action="store_true")
    sp.set_defaults(func=cmd_claim_journal)

    sp = sub.add_parser("build-facility", help="Repair or build nearby Booster Facility (F -> 确认/建造)")
    sp.add_argument("--wait", type=float, default=4.2)
    sp.set_defaults(func=cmd_build_facility)

    sp = sub.add_parser("explore", help="Autonomous patrol with F-loot, combat, and minimap-diff unstuck")
    sp.add_argument("--steps", type=int, default=10)
    sp.add_argument("--step-sec", type=float, default=2.6)
    sp.add_argument("--snap-dir", default=None)
    sp.add_argument("--yaw-scale", type=float, default=nav.DEFAULT_YAW_PX_PER_DEG)
    sp.add_argument("--no-sprint", action="store_true")
    sp.add_argument("--yaw-bias", type=int, default=0)
    sp.set_defaults(func=cmd_explore)

    sp = sub.add_parser("bg-explore", help="Zero-focus-hijack background exploration through the Chrome bridge")
    sp.add_argument("--steps", type=int, default=10)
    sp.add_argument("--step-sec", type=float, default=2.4)
    sp.add_argument("--snap-dir", default=None)
    sp.add_argument("--require-unfocused", action="store_true")
    sp.set_defaults(func=cmd_explore, yaw_scale=nav.DEFAULT_YAW_PX_PER_DEG)

    sp = sub.add_parser("coop-explore", help="Idle-aware cooperative background exploration loop (auto-exits Home Ranch)")
    sp.add_argument("--idle-sec", type=float, default=15.0)
    sp.add_argument("--steps", type=int, default=12)
    sp.add_argument("--step-sec", type=float, default=2.4)
    sp.add_argument("--no-exit-home", action="store_true")
    sp.add_argument("--max-wait", type=float, default=90.0)
    sp.add_argument("--snap-dir", default=None)
    sp.set_defaults(func=cmd_coop_explore)

    # 2.5D A* Navmesh
    sp = sub.add_parser("nav-bake", help="Bake 1920x1080 world map screenshot into cached 2.5D costmap")
    sp.add_argument("--map", required=True)
    sp.add_argument("--name", default="sprout_valley")
    sp.add_argument("--cell", type=int, default=6)
    sp.add_argument("--px-per-sec", type=float, default=34.0)
    sp.add_argument("--cache-dir", default=navmesh.DEFAULT_CACHE_DIR)
    sp.add_argument("--preview", default=None)
    sp.add_argument("--show-clearance", action="store_true")
    sp.set_defaults(func=cmd_nav_bake)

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
    sp.set_defaults(func=cmd_nav_plan)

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
    sp.set_defaults(func=cmd_nav_obstacle)

    sp = sub.add_parser("nav-localize", help="Localize player (x, y) on baked world map from minimap terrain correlation")
    sp.add_argument("--name", default="sprout_valley")
    sp.add_argument("--frame", default=None)
    sp.add_argument("--hint", nargs=2, type=float, default=None, metavar=("X", "Y"))
    sp.add_argument("--radius", type=float, default=260.0)
    sp.add_argument("--cache-dir", default=navmesh.DEFAULT_CACHE_DIR)
    sp.set_defaults(func=cmd_nav_localize)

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
    sp.set_defaults(func=cmd_nav_goto)

    # Template Matching, RapidOCR, Anomaly Recovery & ONNX YOLO
    sp = sub.add_parser("ocr", help="Run optional RapidOCR on live cloud frame or offline image ROI")
    sp.add_argument("--frame", default=None)
    sp.add_argument("--roi", nargs=4, type=int, default=None, metavar=("X1", "Y1", "X2", "Y2"))
    sp.add_argument("--min-score", type=float, default=0.48)
    sp.set_defaults(func=cmd_ocr)

    sp = sub.add_parser("read-f", help="Read active [F] interact prompt and classify target")
    sp.add_argument("--frame", default=None)
    sp.set_defaults(func=cmd_read_f)

    sp = sub.add_parser("hud-markers", help="Detect 3D floating markers (chest/challenge/wumi/egg) + optional OCR distance")
    sp.add_argument("--frame", default=None)
    sp.add_argument("--kinds", nargs="*", default=None)
    sp.add_argument("--threshold", type=float, default=0.74)
    sp.add_argument("--no-ocr", action="store_true")
    sp.set_defaults(func=cmd_hud_markers)

    sp = sub.add_parser("map-pois", help="Extract world-map POIs (Star Veins, locked facilities, shops, bosses)")
    sp.add_argument("--frame", default=None)
    sp.add_argument("--ocr", action="store_true")
    sp.set_defaults(func=cmd_map_pois)

    sp = sub.add_parser("check-anomaly", help="Detect death revive / tutorial / confirm dialog / build panel / floating tip")
    sp.add_argument("--frame", default=None)
    sp.add_argument("--no-ocr", action="store_true")
    sp.set_defaults(func=cmd_check_anomaly)

    sp = sub.add_parser("recover", help="Automatically recover from anomalous screen back to open-world HUD")
    sp.add_argument("--auto-confirm", action="store_true")
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("--frame", default=None)
    sp.set_defaults(func=cmd_recover)

    sp = sub.add_parser("yolo-detect", help="Run optional ONNX YOLO (models/azp_yolo.onnx) or hybrid CV/template fallback")
    sp.add_argument("--frame", default=None)
    sp.add_argument("--model", default=detector.DEFAULT_MODEL_PATH)
    sp.add_argument("--conf", type=float, default=0.35)
    sp.add_argument("--classes", nargs="*", default=None)
    sp.add_argument("--ocr", action="store_true")
    sp.set_defaults(func=cmd_yolo_detect)

    sp = sub.add_parser("yolo-bench", help="Benchmark ONNXRuntime or hybrid detector inference latency")
    sp.add_argument("--frame", default=None)
    sp.add_argument("--model", default=detector.DEFAULT_MODEL_PATH)
    sp.add_argument("--conf", type=float, default=0.35)
    sp.add_argument("--runs", type=int, default=5)
    sp.set_defaults(func=cmd_yolo_bench)

    sp = sub.add_parser("yolo-init-dataset", help="Bootstrap UID-masked Ultralytics dataset from snaps/")
    sp.add_argument("--out", default=detector.DEFAULT_DATASET_DIR)
    sp.add_argument("--snaps", default="snaps")
    sp.add_argument("--val-ratio", type=float, default=0.15)
    sp.add_argument("--max-images", type=int, default=120)
    sp.add_argument("--no-mask-uid", action="store_true")
    sp.set_defaults(func=cmd_yolo_init_dataset)

    sp = sub.add_parser("yolo-prelabel", help="Auto-generate initial YOLO .txt labels via HybridDetector")
    sp.add_argument("--dataset", default=detector.DEFAULT_DATASET_DIR)
    sp.add_argument("--min-score", type=float, default=0.76)
    sp.set_defaults(func=cmd_yolo_prelabel)

    return p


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
