"""Modular Windows CLI package for AzurPromilia (蓝色星原) automation."""
from __future__ import annotations

import argparse
import sys

from . import cloud_cmds, gameplay_cmds, input_cmds, nav_cmds, perception_cmds, quest_cmds, route_cmds
from .cloud_cmds import cmd_bg_explore, cmd_bg_snap, cmd_bg_test, cmd_cloud
from .common import _build_cloud_config, _is_cloud, _load_frame_or_capture, _open_cloud, _out, add_global_cloud_args
from .gameplay_cmds import (
    cmd_build_facility,
    cmd_capture,
    cmd_claim_codex,
    cmd_claim_daily,
    cmd_claim_events,
    cmd_claim_journal,
    cmd_claim_valley,
    cmd_combat,
    cmd_coop_explore,
    cmd_dialog,
    cmd_dismiss,
    cmd_exit_home,
    cmd_explore,
    cmd_home_harvest,
    cmd_interact,
    cmd_kibo_puzzle,
    cmd_mount,
    cmd_move,
    cmd_scan360,
    cmd_solve_cabbage,
    cmd_solve_race,
    cmd_solve_zuzanka,
    cmd_teleport,
    cmd_turn,
    cmd_world_map,
)
from .input_cmds import (
    cmd_click,
    cmd_drag,
    cmd_focus,
    cmd_hold,
    cmd_key,
    cmd_scroll,
    cmd_snap,
    cmd_status,
    cmd_type,
)
from .nav_cmds import (
    cmd_fly_bearing,
    cmd_goto_bearing,
    cmd_hunt_pois,
    cmd_land,
    cmd_nav_bake,
    cmd_nav_goto,
    cmd_nav_localize,
    cmd_nav_obstacle,
    cmd_nav_plan,
    cmd_pois,
    cmd_solve_puzzle,
)
from .perception_cmds import (
    _match_ocr_text,
    cmd_check_anomaly,
    cmd_click_text,
    cmd_find,
    cmd_hud_markers,
    cmd_map_pois,
    cmd_mask_uid,
    cmd_ocr,
    cmd_read_f,
    cmd_recover,
    cmd_yolo_bench,
    cmd_yolo_detect,
    cmd_yolo_init_dataset,
    cmd_yolo_prelabel,
)


from .quest_cmds import (
    cmd_quest_dialog,
    cmd_quest_follow,
    cmd_quest_list,
    cmd_quest_status,
    cmd_quest_track,
    cmd_quest_warp,
)
from .route_cmds import (
    cmd_route_locate,
    cmd_route_run,
    cmd_route_validate,
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="azp",
        description="AzurPromilia (蓝色星原) Open-World Automation CLI (PC & Built-in CloudShell)",
    )
    add_global_cloud_args(p)
    sub = p.add_subparsers(dest="cmd", required=True)

    input_cmds.register_parsers(sub)
    gameplay_cmds.register_parsers(sub)
    nav_cmds.register_parsers(sub)
    perception_cmds.register_parsers(sub)
    cloud_cmds.register_parsers(sub)
    quest_cmds.register_parsers(sub)
    route_cmds.register_parsers(sub)

    return p


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args()
    if _is_cloud(args) and args.cmd != "cloud":
        from azp import cloud

        cloud.set_active_cloud_backend(_open_cloud(args))
        try:
            args.func(args)
        finally:
            cloud.set_active_cloud_backend(None)
    else:
        args.func(args)


__all__ = [
    "_build_cloud_config",
    "_is_cloud",
    "_load_frame_or_capture",
    "_match_ocr_text",
    "_open_cloud",
    "_out",
    "build_parser",
    "cmd_bg_explore",
    "cmd_bg_snap",
    "cmd_bg_test",
    "cmd_build_facility",
    "cmd_capture",
    "cmd_check_anomaly",
    "cmd_claim_codex",
    "cmd_claim_daily",
    "cmd_claim_events",
    "cmd_claim_journal",
    "cmd_claim_valley",
    "cmd_click",
    "cmd_click_text",
    "cmd_cloud",
    "cmd_combat",
    "cmd_coop_explore",
    "cmd_dialog",
    "cmd_dismiss",
    "cmd_drag",
    "cmd_exit_home",
    "cmd_explore",
    "cmd_find",
    "cmd_fly_bearing",
    "cmd_focus",
    "cmd_goto_bearing",
    "cmd_hold",
    "cmd_home_harvest",
    "cmd_hud_markers",
    "cmd_hunt_pois",
    "cmd_interact",
    "cmd_key",
    "cmd_kibo_puzzle",
    "cmd_land",
    "cmd_map_pois",
    "cmd_mask_uid",
    "cmd_mount",
    "cmd_move",
    "cmd_nav_bake",
    "cmd_nav_goto",
    "cmd_nav_localize",
    "cmd_nav_obstacle",
    "cmd_nav_plan",
    "cmd_ocr",
    "cmd_pois",
    "cmd_quest_dialog",
    "cmd_quest_follow",
    "cmd_quest_list",
    "cmd_quest_status",
    "cmd_quest_track",
    "cmd_quest_warp",
    "cmd_read_f",
    "cmd_recover",
    "cmd_route_locate",
    "cmd_route_run",
    "cmd_route_validate",
    "cmd_scan360",
    "cmd_scroll",
    "cmd_snap",
    "cmd_solve_cabbage",
    "cmd_solve_puzzle",
    "cmd_solve_race",
    "cmd_solve_zuzanka",
    "cmd_status",
    "cmd_teleport",
    "cmd_turn",
    "cmd_type",
    "cmd_world_map",
    "cmd_yolo_bench",
    "cmd_yolo_detect",
    "cmd_yolo_init_dataset",
    "cmd_yolo_prelabel",
    "main",
]
