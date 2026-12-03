"""CloudShell lifecycle and zero-focus background play CLI subcommands."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

from .common import _open_cloud, _out


def cmd_bg_snap(args: argparse.Namespace) -> None:
    from azp.win import capture_background, find_game_window, is_focused, user_idle_seconds

    gw = find_game_window()
    t0 = time.perf_counter()
    img = capture_background(gw=gw, scale=args.scale, save_path=args.out)
    ms = round((time.perf_counter() - t0) * 1000.0, 2)
    _out(
        {
            "backend": getattr(args, "backend", "pc"),
            "saved": args.out,
            "size": list(img.size),
            "focused": is_focused(gw),
            "capture_ms": ms,
            "idle_sec": user_idle_seconds(),
        },
        indent=None,
    )


def cmd_bg_test(args: argparse.Namespace) -> None:
    from azp import bg_play

    _out(bg_play.probe_background_gamepad())


def cmd_bg_explore(args: argparse.Namespace) -> None:
    from azp import bg_play

    res = bg_play.bg_explore(
        steps=args.steps,
        step_sec=args.step_sec,
        snap_dir=args.snap_dir,
        require_unfocused=args.require_unfocused,
    )
    _out(res)


def cmd_cloud(args: argparse.Namespace) -> None:
    from azp import cloud

    action = args.cloud_cmd
    if action == "build":
        build_script = os.path.join(cloud.ROOT_DIR, "CloudShell", "build.py")
        if not os.path.isfile(build_script):
            raise SystemExit(f"CloudShell build script not found: {build_script}")
        cmd = [sys.executable, build_script]
        if getattr(args, "arch", None):
            cmd.extend(["--arch", args.arch])
        if getattr(args, "debug", False):
            cmd.extend(["--config", "Debug"])
        elif getattr(args, "config", None):
            cmd.extend(["--config", args.config])
        if getattr(args, "webview2_sdk_dir", None):
            cmd.extend(["--webview2-sdk-dir", args.webview2_sdk_dir])
        if getattr(args, "clean", False):
            cmd.append("--clean")
        if getattr(args, "extra", None):
            cmd.extend(args.extra)
        proc = subprocess.run(cmd, cwd=cloud.ROOT_DIR)
        if proc.returncode != 0:
            raise SystemExit(proc.returncode)
        exe = cloud.find_cloud_exe(explicit_path=getattr(args, "cloud_exe", None))
        _out({"ok": True, "action": "build", "exe": exe, "exe_exists": bool(exe)})
        return

    cb = _open_cloud(args)
    if action == "launch":
        gw = cb.launch(wait_timeout=args.wait, reuse_existing=not args.no_reuse)
        _out(
            {
                "ok": True,
                "action": "launch",
                "hwnd": gw.hwnd,
                "pid": gw.pid,
                "title": gw.title,
                "size": [gw.width, gw.height],
                "client_rect": list(gw.client_rect),
                "url": cb.config.url,
                "exe": cb.config.resolve_exe(),
                "user_data_dir": os.path.abspath(str(cb.config.user_data_dir)),
                "hide_floating_ball": cb.config.hide_floating_ball,
            }
        )
        return

    if action == "close":
        res = cb.close(timeout=args.timeout)
        _out(res)
        return

    if action == "reconnect":
        from azp import ocr_tpl, vision

        gw = cb.find_window(auto_launch=True)
        t0 = time.monotonic()
        timeout = max(10.0, float(args.timeout))
        stage = "already_in_world"
        img = cb.capture(gw=gw)
        hud = vision.check_hud_state(img)
        if not hud["in_world_hud"]:
            stage = "connecting"
            use_ocr = ocr_tpl.is_ocr_available()
            fallback_start = False
            clicked_journey = False
            while (time.monotonic() - t0) < timeout:
                img = cb.capture(gw=gw)
                hud = vision.check_hud_state(img)
                if hud["in_world_hud"]:
                    stage = "in_world"
                    break
                elapsed = time.monotonic() - t0
                clicked_ocr = False
                if use_ocr:
                    items = ocr_tpl.ocr_roi(img, roi=(0, 0, 1920, 1080), min_score=0.50).get("items") or []
                    for kw, st_name in (
                        ("开始游戏", "clicked_start_game"),
                        ("立即体验", "clicked_start_game"),
                        ("继续游戏", "clicked_start_game"),
                        ("重新连接", "clicked_reconnect"),
                        ("开始旅程", "clicked_start_journey"),
                        ("点击进入", "clicked_start_journey"),
                        ("确认", "clicked_confirm"),
                        ("确定", "clicked_confirm"),
                    ):
                        for item in items:
                            if kw in str(item.get("text", "")):
                                cx, cy = item["center"]
                                cb.click(float(cx) / 1920.0, float(cy) / 1080.0, normalized=True, gw=gw)
                                stage = st_name
                                if st_name == "clicked_start_journey":
                                    clicked_journey = True
                                clicked_ocr = True
                                break
                        if clicked_ocr:
                            break
                elif not fallback_start and elapsed >= 3.0:
                    cb.click(960.0 / 1920.0, 640.0 / 1080.0, normalized=True, gw=gw)
                    time.sleep(0.8)
                    cb.click(1550.0 / 1920.0, 965.0 / 1080.0, normalized=True, gw=gw)
                    fallback_start = True
                    stage = "clicked_start_game"
                elif not use_ocr and not clicked_journey and elapsed >= 22.0:
                    cb.click(960.0 / 1920.0, 880.0 / 1080.0, normalized=True, gw=gw)
                    clicked_journey = True
                    stage = "clicked_start_journey"
                time.sleep(3.0 if clicked_ocr else 2.2)
        _out(
            {
                "ok": bool(hud["in_world_hud"]),
                "action": "reconnect",
                "stage": stage,
                "elapsed_sec": round(time.monotonic() - t0, 1),
                "hud": hud,
            }
        )
        return

    # action == "status"
    info = cb.info()
    if info.get("running"):
        from azp import coop, vision
        from azp.win import is_focused

        gw = cb.find_window(auto_launch=False)
        img = cb.capture(gw=gw)
        info["focused"] = is_focused(gw)
        info["hud"] = vision.check_hud_state(img)
        info["in_home_ranch"] = coop.is_home_ranch(img)
        info["minimap"] = vision.analyze_minimap(img)
        info["red_dots"] = vision.detect_red_dots(img)
    _out(info)


def register_parsers(sub: argparse._SubParsersAction) -> None:
    s = sub.add_parser("bg-snap", help="Capture game screenshot in background via PrintWindow")
    s.add_argument("--out", required=True)
    s.add_argument("--scale", type=float, default=0.75)
    s.set_defaults(func=cmd_bg_snap)

    s = sub.add_parser("bg-test", help="Test whether ViGEmBus virtual Xbox controller moves camera while unfocused")
    s.set_defaults(func=cmd_bg_test)

    s = sub.add_parser("bg-explore", help="Zero-focus-hijack background exploration via PrintWindow + ViGEmBus")
    s.add_argument("--steps", type=int, default=10)
    s.add_argument("--step-sec", type=float, default=2.4)
    s.add_argument("--snap-dir", default=None)
    s.add_argument("--require-unfocused", action="store_true")
    s.set_defaults(func=cmd_bg_explore)

    # Built-in WebView2 CloudShell lifecycle commands
    sc = sub.add_parser("cloud", help="Manage built-in WebView2 CloudShell (azp-cloud.exe): launch, status, close, build")
    csub = sc.add_subparsers(dest="cloud_cmd", required=True)

    cl = csub.add_parser("launch", help="Launch azp-cloud.exe detached and wait for Azp.CloudShell window")
    cl.add_argument("--exe", default=None, help="Explicit path to azp-cloud.exe")
    cl.add_argument("--url", default=None, help="Cloud URL or preset (manjuu, manjuu-alt, 163, or http(s)://...)")
    cl.add_argument("--width", type=int, default=None, help="Client width in physical px (default 1280)")
    cl.add_argument("--height", type=int, default=None, help="Client height in physical px (default 720)")
    cl.add_argument("--title", default=None, help="Window title (default AZP CloudShell)")
    cl.add_argument("--user-data", default=None, help="Persistent WebView2 user-data directory")
    cl.add_argument("--log-file", default=None, help="Log file path")
    cl.add_argument("--inject", action="append", default=None, help="Repeatable JS file to inject on document created")
    cl.add_argument("--devtools", action="store_true", help="Open WebView2 DevTools")
    cl.add_argument("--debug-port", type=int, default=None, help="Remote debugging port")
    cl.add_argument("--disable-webgl2", action="store_true", help="Disable WebGL2 inside CloudShell")
    cl.add_argument(
        "--hide-floating-ball",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Auto-hide cloud gaming floating ball & latency badge during background/automation (default: enabled; hot-toggles running shell)",
    )
    cl.add_argument("--wait", type=float, default=30.0, help="Seconds to wait for window creation")
    cl.add_argument("--no-reuse", action="store_true", help="Spawn a new instance instead of reusing existing window")
    cl.set_defaults(func=cmd_cloud)

    cs = csub.add_parser("status", help="Inspect CloudShell executable, running window, capture speed, and HUD state")
    cs.add_argument("--title", default=None, help="Window title to query")
    cs.set_defaults(func=cmd_cloud)

    cc = csub.add_parser("close", help="Gracefully close CloudShell via WM_CLOSE (preserving WebView2 login profile)")
    cc.add_argument("--title", default=None, help="Window title to close")
    cc.add_argument("--timeout", type=float, default=5.0, help="Seconds to wait before force termination")
    cc.set_defaults(func=cmd_cloud)

    cr = csub.add_parser("reconnect", help="Recover from CloudShell idle disconnect (code=1020 -> 开始游戏 -> 开始旅程)")
    cr.add_argument("--title", default=None, help="Window title to reconnect")
    cr.add_argument("--timeout", type=float, default=75.0, help="Max seconds to wait for open-world HUD")
    cr.set_defaults(func=cmd_cloud)

    cb = csub.add_parser("build", help="Compile native C++20 WebView2 CloudShell (CloudShell/dist/azp-cloud.exe)")
    cb.add_argument("--arch", choices=["x64", "arm64"], default=None, help="Target architecture (default: x64)")
    cb.add_argument("--config", choices=["RelWithDebInfo", "Debug"], default=None, help="CMake build configuration")
    cb.add_argument("--webview2-sdk-dir", default=None, help="Optional extracted Microsoft.Web.WebView2 NuGet root")
    cb.add_argument("--clean", action="store_true", help="Clean build directory before compiling")
    cb.add_argument("--debug", action="store_true", help="Shorthand for --config Debug")
    cb.add_argument("extra", nargs=argparse.REMAINDER, help="Extra arguments forwarded to CloudShell/build.py")
    cb.set_defaults(func=cmd_cloud)
