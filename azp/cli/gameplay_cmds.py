"""Gameplay actions, reward claiming, world ops, coop exploration, and minigame CLI subcommands."""
from __future__ import annotations

import argparse

from .common import JOURNAL_TABS, KIBO_ELEMENTS, MOUNT_SLOTS, WORLD_ZONES, _out


def cmd_move(args: argparse.Namespace) -> None:
    from azp import actions

    actions.walk(direction=args.dir, duration=args.sec, sprint=args.sprint, jump=args.jump, spam_f=args.spam_f)
    _out({"ok": True, "dir": args.dir, "sec": args.sec, "sprint": args.sprint, "spam_f": args.spam_f}, indent=None)


def cmd_turn(args: argparse.Namespace) -> None:
    from azp import actions

    actions.turn_camera(args.dx, args.dy, steps=args.steps)
    _out({"ok": True, "dx": args.dx, "dy": args.dy}, indent=None)


def cmd_interact(args: argparse.Namespace) -> None:
    from azp import actions

    actions.interact_spam(taps=args.taps, interval=args.interval)
    _out({"ok": True, "taps": args.taps}, indent=None)


def cmd_kibo_puzzle(args: argparse.Namespace) -> None:
    from azp import actions

    res = actions.kibo_puzzle(args.element, wait_after=args.wait)
    _out(res, indent=None)


def cmd_mount(args: argparse.Namespace) -> None:
    from azp import actions

    if args.select:
        _out(actions.select_mount(args.select), indent=None)
    else:
        _out(actions.toggle_mount(), indent=None)


def cmd_dismiss(args: argparse.Namespace) -> None:
    from azp import actions

    _out(actions.dismiss_reward(clicks=args.clicks, interval=args.interval), indent=None)


def cmd_teleport(args: argparse.Namespace) -> None:
    from azp import actions

    res = actions.map_teleport(args.x, args.y, open_map_first=not args.map_open, timeout=args.timeout)
    _out(res)


def cmd_scan360(args: argparse.Namespace) -> None:
    from azp import actions

    res = actions.scan360(args.out_dir, prefix=args.prefix, yaw_step=args.yaw_step, scale=args.scale)
    _out(res)


def cmd_solve_zuzanka(args: argparse.Namespace) -> None:
    from azp import minigames

    res = minigames.solve_zuzanka_ladder(
        target_x=args.target_x,
        tolerance_px=args.tol,
        lead_sec=args.lead,
        max_drops=args.max_drops,
        settle_sec=args.settle,
    )
    _out(res)


def cmd_solve_race(args: argparse.Namespace) -> None:
    from azp import minigames

    res = minigames.solve_mount_race(
        max_sec=args.max_sec,
        gain=args.gain,
        restart=args.restart,
        sprint=not args.no_sprint,
        model_path=args.model,
    )
    _out(res)


def cmd_solve_cabbage(args: argparse.Namespace) -> None:
    from azp import minigames

    res = minigames.solve_cabbage_run(
        max_sec=args.max_sec,
        gain=args.gain,
        model_path=args.model,
    )
    _out(res)


def cmd_capture(args: argparse.Namespace) -> None:
    from azp import actions

    _out(actions.capture_kibo(throws=args.throws, wait_sec=args.wait), indent=None)


def cmd_claim_daily(args: argparse.Namespace) -> None:
    from azp import actions

    r1 = actions.claim_daily_activity(task_clicks=args.tasks)
    r2 = actions.claim_travelogue_bp()
    _out({"ok": True, "daily": r1, "bp": r2})


def cmd_claim_valley(args: argparse.Namespace) -> None:
    from azp import actions

    res = actions.claim_valley_treasure(lv_clicks=args.clicks)
    _out(res)


def cmd_claim_events(args: argparse.Namespace) -> None:
    from azp import actions

    res = actions.claim_event_rewards(journal_clicks=args.clicks)
    _out(res)


def cmd_claim_codex(args: argparse.Namespace) -> None:
    from azp import actions

    res = actions.claim_codex_rewards(clicks=args.clicks)
    _out(res)


def cmd_claim_journal(args: argparse.Namespace) -> None:
    from azp import actions

    tabs = tuple(args.tabs) if args.tabs else ("home", "adventure", "companion", "trial")
    res = actions.claim_journal_rewards(
        tabs=tabs,
        clicks_per_tab=args.clicks,
        claim_milestones=not args.no_milestones,
    )
    _out(res)


def cmd_build_facility(args: argparse.Namespace) -> None:
    from azp import actions

    res = actions.build_booster_facility(wait_after=args.wait)
    _out(res)


def cmd_world_map(args: argparse.Namespace) -> None:
    from azp import actions

    res = actions.switch_world_zone(args.zone, open_map_first=not args.map_open)
    _out(res)


def cmd_exit_home(args: argparse.Namespace) -> None:
    from azp import actions

    res = actions.exit_home_ranch(timeout=args.timeout)
    _out(res)


def cmd_home_harvest(args: argparse.Namespace) -> None:
    from azp import actions

    res = actions.home_harvest(return_to_world=not args.stay, timeout=args.timeout)
    _out(res)


def cmd_coop_explore(args: argparse.Namespace) -> None:
    from azp import coop

    res = coop.coop_explore(
        steps=args.steps,
        idle_threshold=args.idle_sec,
        max_idle_wait=args.max_wait,
        step_sec=args.step_sec,
        snap_dir=args.snap_dir,
        auto_exit_home=not args.no_exit_home,
    )
    _out(res)


def cmd_combat(args: argparse.Namespace) -> None:
    from azp import actions

    res = actions.combat_burst(
        duration=args.sec,
        switch_chars=not args.no_switch,
        summon_kibo=not args.no_kibo,
        early_exit=not args.no_early_exit,
    )
    _out(res)


def cmd_dialog(args: argparse.Namespace) -> None:
    from azp import actions

    res = actions.dialog_advance(max_steps=args.max, interval=args.interval)
    _out(res)


def cmd_explore(args: argparse.Namespace) -> None:
    from azp import actions

    res = actions.explore_loop(
        steps=args.steps,
        step_sec=args.step_sec,
        sprint=not args.no_sprint,
        snap_dir=args.snap_dir,
        yaw_bias=args.yaw_bias,
    )
    _out(res)


def register_parsers(sub: argparse._SubParsersAction) -> None:
    s = sub.add_parser("move", help="Move character via WASD")
    s.add_argument("--dir", default="w", help="Any combination of w/a/s/d")
    s.add_argument("--sec", type=float, default=2.0)
    s.add_argument("--sprint", action="store_true")
    s.add_argument("--jump", action="store_true")
    s.add_argument("--spam-f", action="store_true")
    s.set_defaults(func=cmd_move)

    s = sub.add_parser("walk", help="Walk character via WASD (alias of move without sprint)")
    s.add_argument("--dir", default="w", help="Any combination of w/a/s/d")
    s.add_argument("--sec", type=float, default=2.0)
    s.add_argument("--jump", action="store_true")
    s.add_argument("--spam-f", action="store_true")
    s.set_defaults(func=cmd_move, sprint=False)

    s = sub.add_parser("run", help="Sprint character via WASD + Shift (alias of move --sprint)")
    s.add_argument("--dir", default="w", help="Any combination of w/a/s/d")
    s.add_argument("--sec", type=float, default=2.0)
    s.add_argument("--jump", action="store_true")
    s.add_argument("--spam-f", action="store_true")
    s.set_defaults(func=cmd_move, sprint=True)

    s = sub.add_parser("turn", help="Rotate 3D camera via relative mouse movement")
    s.add_argument("--dx", type=int, required=True)
    s.add_argument("--dy", type=int, default=0)
    s.add_argument("--steps", type=int, default=12)
    s.set_defaults(func=cmd_turn)

    s = sub.add_parser("interact", help="Spam F to loot/open/interact")
    s.add_argument("--taps", type=int, default=5)
    s.add_argument("--interval", type=float, default=0.18)
    s.set_defaults(func=cmd_interact)

    s = sub.add_parser("kibo-puzzle", help="Open Kibo wheel (hold Q) and cast element puzzle skill")
    s.add_argument("element", choices=list(KIBO_ELEMENTS))
    s.add_argument("--wait", type=float, default=2.8)
    s.set_defaults(func=cmd_kibo_puzzle)

    s = sub.add_parser("mount", help="Toggle Kibo mount (T) or select a specific mount from hold-T wheel")
    s.add_argument("--select", choices=list(MOUNT_SLOTS), default=None, help="Select specific mount (bird/wolf) via hold-T wheel")
    s.set_defaults(func=cmd_mount)

    s = sub.add_parser("dismiss", help="Dismiss reward popups")
    s.add_argument("--clicks", type=int, default=2)
    s.add_argument("--interval", type=float, default=0.7)
    s.set_defaults(func=cmd_dismiss)

    s = sub.add_parser("teleport", help="Open map, click waypoint (x, y), click 传送, wait for HUD")
    s.add_argument("x", type=float)
    s.add_argument("y", type=float)
    s.add_argument("--map-open", action="store_true", help="Skip pressing M if map is already open")
    s.add_argument("--timeout", type=float, default=18.0)
    s.set_defaults(func=cmd_teleport)

    s = sub.add_parser("scan360", help="Capture 4-direction 360-degree panorama")
    s.add_argument("--out-dir", required=True)
    s.add_argument("--prefix", default="scan")
    s.add_argument("--yaw-step", type=int, default=750)
    s.add_argument("--scale", type=float, default=0.75)
    s.set_defaults(func=cmd_scan360)

    s = sub.add_parser("solve-zuzanka", help="Real-time CV solver for 搭建祖赞卡之梯 totem stacking")
    s.add_argument("--target-x", type=float, default=960.0)
    s.add_argument("--tol", type=float, default=12.0)
    s.add_argument("--lead", type=float, default=0.23)
    s.add_argument("--max-drops", type=int, default=12)
    s.add_argument("--settle", type=float, default=2.05)
    s.set_defaults(func=cmd_solve_zuzanka)

    s = sub.add_parser("solve-race", help="Real-time 25Hz BitBlt steering solver for 坐骑挑战 (ONNX YOLO or anti-crystal CV)")
    s.add_argument("--max-sec", type=float, default=65.0)
    s.add_argument("--gain", type=float, default=0.28)
    s.add_argument("--restart", action="store_true", help="Press P to restart race before steering")
    s.add_argument("--no-sprint", action="store_true")
    s.add_argument("--model", default=None, help="Optional ONNX YOLO model path (auto-uses models/azp_yolo.onnx if present)")
    s.set_defaults(func=cmd_solve_race)

    s = sub.add_parser("solve-cabbage", help="Real-time 25Hz BitBlt seed-chasing solver for 变身菜鸡")
    s.add_argument("--max-sec", type=float, default=45.0)
    s.add_argument("--gain", type=float, default=0.25)
    s.add_argument("--model", default=None, help="Optional ONNX YOLO model path")
    s.set_defaults(func=cmd_solve_cabbage)

    s = sub.add_parser("capture", help="Star-Bond capture Kibo (G -> LMB -> wait -> G)")
    s.add_argument("--throws", type=int, default=1)
    s.add_argument("--wait", type=float, default=3.5)
    s.set_defaults(func=cmd_capture)

    s = sub.add_parser("claim-daily", help="Auto-claim F5 Daily Activity tasks/chests and F2 Battle Pass")
    s.add_argument("--tasks", type=int, default=4)
    s.set_defaults(func=cmd_claim_daily)

    s = sub.add_parser("claim-valley", help="Auto-claim regional Exploration / 山谷秘藏 milestone rewards")
    s.add_argument("--clicks", type=int, default=2)
    s.set_defaults(func=cmd_claim_valley)

    s = sub.add_parser("claim-events", help="Safely claim F1 星临旅记 event rewards")
    s.add_argument("--clicks", type=int, default=2)
    s.set_defaults(func=cmd_claim_events)

    s = sub.add_parser("claim-codex", help="Claim Esc -> 星临图志 -> 调查奖励 star-level Codex rewards")
    s.add_argument("--clicks", type=int, default=3)
    s.set_defaults(func=cmd_claim_codex)

    s = sub.add_parser("claim-journal", help="Open Y (星之旅录), claim completed tasks across tabs & unlocked milestone orbs")
    s.add_argument("--tabs", nargs="+", choices=list(JOURNAL_TABS), default=None)
    s.add_argument("--clicks", type=int, default=2)
    s.add_argument("--no-milestones", action="store_true")
    s.set_defaults(func=cmd_claim_journal)

    s = sub.add_parser("build-facility", help="Repair or build a nearby Booster Facility (增效设施) via F -> 确认/建造")
    s.add_argument("--wait", type=float, default=4.2)
    s.set_defaults(func=cmd_build_facility)

    s = sub.add_parser("world-map", help="Switch region map via 世界地图 (charlulu / sprout_valley)")
    s.add_argument("zone", choices=list(WORLD_ZONES))
    s.add_argument("--map-open", action="store_true", help="Skip pressing M if map is already open")
    s.set_defaults(func=cmd_world_map)

    s = sub.add_parser("exit-home", help="Exit Home Ranch (星临者的家园) via H -> 确认 and wait for open-world HUD")
    s.add_argument("--timeout", type=float, default=25.0)
    s.set_defaults(func=cmd_exit_home)

    s = sub.add_parser("home-harvest", help="Enter Home Ranch (H), one-click harvest all production buildings (尘石/矿/木/结晶), and return")
    s.add_argument("--stay", action="store_true", help="Stay inside Home Ranch instead of returning to open world")
    s.add_argument("--timeout", type=float, default=25.0)
    s.set_defaults(func=cmd_home_harvest)

    s = sub.add_parser("coop-explore", help="Idle-aware cooperative exploration (runs only when user is physically idle)")
    s.add_argument("--steps", type=int, default=12)
    s.add_argument("--idle-sec", type=float, default=15.0)
    s.add_argument("--max-wait", type=float, default=90.0)
    s.add_argument("--step-sec", type=float, default=2.4)
    s.add_argument("--snap-dir", default=None)
    s.add_argument("--no-exit-home", action="store_true", help="Do not auto-exit Home Ranch when detected")
    s.set_defaults(func=cmd_coop_explore)

    s = sub.add_parser("combat", help="Run active combat rotation")
    s.add_argument("--sec", type=float, default=6.0)
    s.add_argument("--no-switch", action="store_true")
    s.add_argument("--no-kibo", action="store_true")
    s.add_argument("--no-early-exit", action="store_true", help="Keep fighting for full duration (good for multi-wave rifts)")
    s.set_defaults(func=cmd_combat)

    s = sub.add_parser("dialog", help="Advance dialogue/popups back to open-world HUD")
    s.add_argument("--max", type=int, default=20)
    s.add_argument("--interval", type=float, default=0.45)
    s.set_defaults(func=cmd_dialog)

    s = sub.add_parser("explore", help="Autonomous open-world patrol, loot, and combat loop")
    s.add_argument("--steps", type=int, default=12)
    s.add_argument("--step-sec", type=float, default=2.6)
    s.add_argument("--no-sprint", action="store_true")
    s.add_argument("--snap-dir", default=None)
    s.add_argument("--yaw-bias", type=int, default=0)
    s.set_defaults(func=cmd_explore)
