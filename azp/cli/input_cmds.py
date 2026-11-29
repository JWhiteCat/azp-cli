"""Low-level window inspection, capture, and keyboard/mouse input CLI subcommands."""
from __future__ import annotations

import argparse
import time

from .common import _is_cloud, _out


def cmd_status(args: argparse.Namespace) -> None:
    from azp import cloud, coop, vision
    from azp.win import capture_client, check_input_privilege, find_game_window, is_focused

    gw = find_game_window()
    t0 = time.perf_counter()
    img = capture_client(gw=gw)
    cap_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    hud = vision.check_hud_state(img)
    mm = vision.analyze_minimap(img)
    priv = check_input_privilege(gw)
    dots = vision.detect_red_dots(img)
    payload = {
        "backend": getattr(args, "backend", "pc"),
        "hwnd": gw.hwnd,
        "pid": gw.pid,
        "title": gw.title,
        "focused": is_focused(gw),
        "client_rect": gw.client_rect,
        "size": [gw.width, gw.height],
        "capture_ms": cap_ms,
        "privilege": priv,
        "hud": hud,
        "in_home_ranch": coop.is_home_ranch(img),
        "minimap": mm,
        "red_dots": dots,
    }
    if _is_cloud(args):
        cb = cloud.get_active_cloud_backend()
        if cb is not None:
            payload["url"] = cb.config.url
            payload["exe"] = cb.config.resolve_exe()
    _out(payload)


def cmd_focus(args: argparse.Namespace) -> None:
    from azp.win import focus_game, is_focused

    gw = focus_game()
    _out({"focused": is_focused(gw), "hwnd": gw.hwnd, "client_rect": gw.client_rect}, indent=None)


def cmd_snap(args: argparse.Namespace) -> None:
    from azp import vision
    from azp.win import capture_client, find_game_window

    gw = find_game_window()
    roi = tuple(args.roi) if args.roi else None
    img = capture_client(gw=gw, roi=roi, scale=args.scale, grid=args.grid, grid_step=args.grid_step, save_path=args.out)
    _out(
        {
            "saved": args.out,
            "size": list(img.size),
            "hud": vision.check_hud_state(img) if roi is None and args.scale == 1.0 else None,
        },
        indent=None,
    )


def cmd_key(args: argparse.Namespace) -> None:
    from azp import input_ctl as ctl
    from azp.win import focus_game

    focus_game()
    for i in range(args.repeat):
        ctl.tap(args.key, hold=args.hold, after=args.interval if i + 1 < args.repeat else 0.05)
    _out({"ok": True, "backend": args.backend, "key": args.key, "repeat": args.repeat}, indent=None)


def cmd_hold(args: argparse.Namespace) -> None:
    from azp import input_ctl as ctl
    from azp.win import focus_game

    focus_game()
    ctl.hold_keys(args.keys, args.sec)
    _out({"ok": True, "backend": args.backend, "keys": args.keys, "sec": args.sec}, indent=None)


def cmd_type(args: argparse.Namespace) -> None:
    from azp import input_ctl as ctl
    from azp.win import focus_game

    focus_game()
    ctl.type_text(args.text, char_delay=args.char_delay)
    _out({"ok": True, "backend": args.backend, "length": len(args.text)}, indent=None)


def cmd_click(args: argparse.Namespace) -> None:
    from azp import input_ctl as ctl
    from azp.win import focus_game

    gw = focus_game()
    ctl.mouse_click_client(
        args.x,
        args.y,
        button=args.button,
        clicks=args.clicks,
        hold=args.hold,
        hold_alt=args.alt,
        gw=gw,
    )
    _out({"ok": True, "x": args.x, "y": args.y, "button": args.button, "clicks": args.clicks}, indent=None)


def cmd_drag(args: argparse.Namespace) -> None:
    from azp import input_ctl as ctl
    from azp.win import focus_game

    gw = focus_game()
    ctl.mouse_drag_client(
        args.x1,
        args.y1,
        args.x2,
        args.y2,
        duration=args.duration,
        steps=args.steps,
        button=args.button,
        gw=gw,
    )
    _out({"ok": True, "from": [args.x1, args.y1], "to": [args.x2, args.y2]}, indent=None)


def cmd_scroll(args: argparse.Namespace) -> None:
    from azp import input_ctl as ctl
    from azp.win import focus_game

    gw = focus_game()
    x, y = (args.at[0], args.at[1]) if args.at else (None, None)
    ctl.mouse_scroll(args.delta, x=x, y=y, gw=gw)
    _out({"ok": True, "delta": args.delta, "at": args.at}, indent=None)


def register_parsers(sub: argparse._SubParsersAction) -> None:
    s = sub.add_parser("status", help="Inspect game window, focus, HUD state, and minimap")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("focus", help="Focus AzurPromilia window")
    s.set_defaults(func=cmd_focus)

    s = sub.add_parser("snap", help="Capture 1920x1080 client screenshot")
    s.add_argument("--out", required=True, help="Output PNG path")
    s.add_argument("--roi", nargs=4, type=int, metavar=("X1", "Y1", "X2", "Y2"))
    s.add_argument("--scale", type=float, default=1.0)
    s.add_argument("--grid", action="store_true")
    s.add_argument("--grid-step", type=int, default=160)
    s.set_defaults(func=cmd_snap)

    s = sub.add_parser("key", help="Tap a hardware scan-code / CloudShell VK key")
    s.add_argument("key")
    s.add_argument("--hold", type=float, default=0.06)
    s.add_argument("--repeat", type=int, default=1)
    s.add_argument("--interval", type=float, default=0.12)
    s.set_defaults(func=cmd_key)

    s = sub.add_parser("hold", help="Hold one or more keys simultaneously for a duration")
    s.add_argument("keys", nargs="+", help="One or more keys to hold (e.g. w shift)")
    s.add_argument("--sec", type=float, default=1.0)
    s.set_defaults(func=cmd_hold)

    s = sub.add_parser("type", help="Type text into active backend (WM_CHAR on CloudShell, Unicode SendInput on PC)")
    s.add_argument("text")
    s.add_argument("--char-delay", type=float, default=0.005)
    s.set_defaults(func=cmd_type)

    s = sub.add_parser("click", help="Click at 1920x1080 client coordinates")
    s.add_argument("x", type=float)
    s.add_argument("y", type=float)
    s.add_argument("--button", default="left", choices=["left", "right", "middle"])
    s.add_argument("--clicks", type=int, default=1)
    s.add_argument("--hold", type=float, default=0.05)
    s.add_argument("--alt", action="store_true", help="Hold Alt to show cursor first")
    s.set_defaults(func=cmd_click)

    s = sub.add_parser("drag", help="Drag between client coordinates")
    s.add_argument("x1", type=float)
    s.add_argument("y1", type=float)
    s.add_argument("x2", type=float)
    s.add_argument("y2", type=float)
    s.add_argument("--duration", type=float, default=0.35)
    s.add_argument("--steps", type=int, default=18)
    s.add_argument("--button", default="left", choices=["left", "right", "middle"])
    s.set_defaults(func=cmd_drag)

    s = sub.add_parser("scroll", help="Mouse wheel scroll (+up/-down)")
    s.add_argument("delta", type=int)
    s.add_argument("--at", nargs=2, type=float, metavar=("X", "Y"))
    s.set_defaults(func=cmd_scroll)
