"""Quest automation CLI commands (quest-status, quest-list, quest-track, quest-dialog, quest-follow)."""

from __future__ import annotations

import argparse

from azp import quests

from .common import _load_frame_or_capture, _out


def cmd_quest_status(args: argparse.Namespace) -> None:
    img = _load_frame_or_capture(args)
    _out(quests.quest_status(img=img, use_ocr=not args.no_ocr))


def cmd_quest_list(args: argparse.Namespace) -> None:
    _out(quests.quest_list(tab=args.tab, scroll_pages=args.pages, keep_open=args.keep_open))


def cmd_quest_track(args: argparse.Namespace) -> None:
    _out(quests.quest_track(args.query or "", tab=args.tab, keep_map=args.keep_map, max_pages=args.pages, row=args.row))


def cmd_quest_dialog(args: argparse.Namespace) -> None:
    _out(quests.quest_dialog(max_steps=args.max_steps, allow_skip=not args.no_skip, step_delay=args.delay))


def cmd_quest_follow(args: argparse.Namespace) -> None:
    _out(
        quests.quest_follow(
            steps=args.steps,
            allow_fly=args.fly,
            allow_combat=not args.no_combat,
            auto_dialog=not args.no_dialog,
            allow_skip=not args.no_skip,
            snap_dir=args.snap_dir,
        )
    )


def cmd_quest_warp(args: argparse.Namespace) -> None:
    _out(quests.quest_warp(query=args.query, timeout=args.timeout, row=args.row))


def register_parsers(sub: argparse._SubParsersAction) -> None:
    p_qs = sub.add_parser("quest-status", help="Inspect HUD quest tracker, minimap blue lotus, 3D marker & [F] prompt")
    p_qs.add_argument("--frame", default=None, help="Optional offline screenshot path")
    p_qs.add_argument("--no-ocr", action="store_true", help="Skip RapidOCR calls")
    p_qs.set_defaults(func=cmd_quest_status)

    p_ql = sub.add_parser("quest-list", help="Open Quest Journal (J) and list quests via OCR")
    p_ql.add_argument("--tab", choices=["side", "main", "companion", "event"], default="side")
    p_ql.add_argument("--pages", type=int, default=2, help="Scroll pages to scan (default 2)")
    p_ql.add_argument("--keep-open", action="store_true", help="Leave Quest Journal open afterwards")
    p_ql.set_defaults(func=cmd_quest_list)

    p_qt = sub.add_parser("quest-track", help="Find and track a quest by name/region substring or 1-based row in Quest Journal (J)")
    p_qt.add_argument("query", nargs="?", default="", help="Quest name or region substring (e.g. '燃起篝火' or '风铃草')")
    p_qt.add_argument("--row", type=int, default=None, help="1-based row index on page 0 (bypasses OCR title matching)")
    p_qt.add_argument("--tab", choices=["side", "main", "companion", "event"], default="side")
    p_qt.add_argument("--pages", type=int, default=3, help="Max scroll pages to search")
    p_qt.add_argument("--keep-map", action="store_true", help="Keep Adventure Map open centered on quest")
    p_qt.set_defaults(func=cmd_quest_track)

    p_qd = sub.add_parser("quest-dialog", help="Smart quest dialog, skip-confirm, dialogue-choice & handover handler")
    p_qd.add_argument("--max-steps", type=int, default=25)
    p_qd.add_argument("--no-skip", action="store_true", help="Do not click top-right SKIP button")
    p_qd.add_argument("--delay", type=float, default=0.9)
    p_qd.set_defaults(func=cmd_quest_dialog)

    p_qf = sub.add_parser("quest-follow", help="Closed-loop autonomous follower for the currently tracked side quest")
    p_qf.add_argument("--steps", type=int, default=10)
    p_qf.add_argument("--fly", action="store_true", help="Use 3D flight when minimap quest marker is far")
    p_qf.add_argument("--no-combat", action="store_true", help="Do not auto-fight enemies")
    p_qf.add_argument("--no-dialog", action="store_true", help="Do not auto-advance dialog/handover")
    p_qf.add_argument("--no-skip", action="store_true", help="Do not click SKIP during auto-dialog")
    p_qf.add_argument("--snap-dir", default=None, help="Optional directory to save step snapshots")
    p_qf.set_defaults(func=cmd_quest_follow)

    p_qw = sub.add_parser("quest-warp", help="Warp to nearest active Star Vein for the tracked (or named/row) quest")
    p_qw.add_argument("query", nargs="?", default=None, help="Optional quest name substring to track & warp to")
    p_qw.add_argument("--row", type=int, default=None, help="Optional 1-based side-quest row index to track & warp to")
    p_qw.add_argument("--timeout", type=float, default=22.0, help="Teleport load timeout in seconds")
    p_qw.set_defaults(func=cmd_quest_warp)
