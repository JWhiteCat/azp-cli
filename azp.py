"""CLI entrypoint for AzurPromilia (蓝色星原) exploration & reusable automation."""
from __future__ import annotations

import sys

# Preserve macOS delegation before importing Windows CLI/backend modules.
if __name__ == "__main__" and sys.platform == "darwin":
    from azp_macos.cli import main as macos_main

    raise SystemExit(macos_main())

import azp.cli as _cli  # noqa: E402
from azp.cli import (  # noqa: E402, F401
    _build_cloud_config,
    _is_cloud,
    _load_frame_or_capture,
    _match_ocr_text,
    _open_cloud,
    _out,
    build_parser,
    cmd_bg_explore,
    cmd_bg_snap,
    cmd_bg_test,
    cmd_build_facility,
    cmd_capture,
    cmd_check_anomaly,
    cmd_claim_codex,
    cmd_claim_daily,
    cmd_claim_events,
    cmd_claim_journal,
    cmd_claim_valley,
    cmd_click,
    cmd_click_text,
    cmd_cloud,
    cmd_combat,
    cmd_coop_explore,
    cmd_dialog,
    cmd_dismiss,
    cmd_drag,
    cmd_exit_home,
    cmd_explore,
    cmd_find,
    cmd_fly_bearing,
    cmd_focus,
    cmd_goto_bearing,
    cmd_hold,
    cmd_home_harvest,
    cmd_hud_markers,
    cmd_hunt_pois,
    cmd_interact,
    cmd_key,
    cmd_kibo_puzzle,
    cmd_land,
    cmd_map_pois,
    cmd_mask_uid,
    cmd_mount,
    cmd_move,
    cmd_nav_bake,
    cmd_nav_goto,
    cmd_nav_localize,
    cmd_nav_obstacle,
    cmd_nav_plan,
    cmd_ocr,
    cmd_pois,
    cmd_read_f,
    cmd_recover,
    cmd_scan360,
    cmd_scroll,
    cmd_snap,
    cmd_solve_cabbage,
    cmd_solve_puzzle,
    cmd_solve_race,
    cmd_solve_zuzanka,
    cmd_status,
    cmd_teleport,
    cmd_turn,
    cmd_type,
    cmd_world_map,
    cmd_yolo_bench,
    cmd_yolo_detect,
    cmd_yolo_init_dataset,
    cmd_yolo_prelabel,
    main,
)

__all__ = list(_cli.__all__)

if __name__ == "__main__":
    main()
