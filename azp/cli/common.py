"""Shared helpers, global cloud flags, and lightweight parser defaults for the Windows AZP CLI."""
from __future__ import annotations

import argparse
import json
import os
from typing import TYPE_CHECKING, Any, Tuple

from azp.cloud_config import ROOT_DIR, normalize_backend_name

if TYPE_CHECKING:
    from PIL import Image
    from azp.cloud import CloudBackend
    from azp.cloud_config import CloudConfig

# Pure parser choice/default constants (kept free of Win32/OCR/ONNX imports for fast --help).
KIBO_ELEMENTS: Tuple[str, ...] = ("fire", "earth", "grass", "ice", "water", "thunder", "light", "dark")
MOUNT_SLOTS: Tuple[str, ...] = ("bird", "wolf")
JOURNAL_TABS: Tuple[str, ...] = ("main", "home", "adventure", "companion", "trial")
WORLD_ZONES: Tuple[str, ...] = ("charlulu", "sprout_valley")
DEFAULT_CACHE_DIR: str = os.path.join(ROOT_DIR, "nav_cache")
DEFAULT_MODEL_PATH: str = os.path.join(ROOT_DIR, "models", "azp_yolo.onnx")
DEFAULT_DATASET_DIR: str = os.path.join(ROOT_DIR, "yolo_dataset")
DEFAULT_SNAPS_DIR: str = os.path.join(ROOT_DIR, "snaps")
DEFAULT_YOLO_CLASSES: Tuple[str, ...] = (
    "chest",
    "chest_locked",
    "star_melody",
    "wumi",
    "ore_stone",
    "kibo_egg",
    "puzzle_prop",
    "race_ring",
    "cabbage_seed",
    "enemy_wild",
)


def _out(payload: Any, *, indent: int | None = 2) -> None:
    """Serialize *payload* as UTF-8 JSON to stdout."""
    print(json.dumps(payload, ensure_ascii=False, indent=indent))


def _is_cloud(args: argparse.Namespace) -> bool:
    return getattr(args, "backend", "pc") == "cloud"


def _build_cloud_config(args: argparse.Namespace) -> CloudConfig:
    from azp.cloud_config import CloudConfig

    def _pick(sub_attr: str, global_attr: str):
        val = getattr(args, sub_attr, None)
        if val is not None and val is not False:
            return val
        return getattr(args, global_attr, None)

    inject_list = list(getattr(args, "cloud_inject", None) or [])
    sub_inject = getattr(args, "inject", None) or []
    inject_list.extend(sub_inject)

    overrides = {
        "exe": _pick("exe", "cloud_exe"),
        "url": _pick("url", "cloud_url"),
        "width": _pick("width", "cloud_width"),
        "height": _pick("height", "cloud_height"),
        "title": _pick("title", "cloud_title"),
        "user_data_dir": _pick("user_data", "cloud_user_data"),
        "log_file": _pick("log_file", "cloud_log_file"),
        "debug_port": _pick("debug_port", "cloud_debug_port"),
        "camera_scale": getattr(args, "cloud_camera_scale", None),
    }
    if getattr(args, "devtools", False) or getattr(args, "cloud_devtools", False):
        overrides["devtools"] = True
    if getattr(args, "disable_webgl2", False) or getattr(args, "cloud_disable_webgl2", False):
        overrides["disable_webgl2"] = True
    sub_hide_ball = getattr(args, "hide_floating_ball", None)
    global_hide_ball = getattr(args, "cloud_hide_floating_ball", None)
    if sub_hide_ball is not None:
        overrides["hide_floating_ball"] = bool(sub_hide_ball)
    elif global_hide_ball is not None:
        overrides["hide_floating_ball"] = bool(global_hide_ball)
    if getattr(args, "cloud_auto_launch", False):
        overrides["auto_launch"] = True
    if inject_list:
        overrides["inject"] = tuple(inject_list)
    return CloudConfig.from_env(**overrides)


def _open_cloud(args: argparse.Namespace) -> CloudBackend:
    from azp import cloud

    return cloud.CloudBackend(_build_cloud_config(args))


def _load_frame_or_capture(args: argparse.Namespace) -> Image.Image:
    frame = getattr(args, "frame", None)
    if frame:
        from PIL import Image

        return Image.open(frame).convert("RGB")
    from azp.win import capture_client, find_game_window

    gw = find_game_window()
    return capture_client(gw=gw)


def add_global_cloud_args(parser: argparse.ArgumentParser) -> None:
    """Register global ``--backend`` and ``--cloud-*`` flags on the root CLI parser."""
    env_backend = normalize_backend_name(os.environ.get("AZP_BACKEND", "pc"))
    parser.add_argument(
        "--backend",
        type=normalize_backend_name,
        choices=["pc", "cloud"],
        default=env_backend,
        help="Execution backend: pc (Windows client) or cloud (built-in WebView2 CloudShell; aliases: cloud_web, cloudweb)",
    )
    parser.add_argument("--cloud-exe", default=None, help="Path to azp-cloud.exe (auto-detected or AZP_CLOUD_EXE)")
    parser.add_argument("--cloud-url", default=None, help="Cloud game URL or preset (manjuu, manjuu-alt, 163, or http(s)://...)")
    parser.add_argument("--cloud-width", type=int, default=None, help="CloudShell physical client width (default 1280)")
    parser.add_argument("--cloud-height", type=int, default=None, help="CloudShell physical client height (default 720)")
    parser.add_argument("--cloud-title", default=None, help="CloudShell window title (default AZP CloudShell)")
    parser.add_argument("--cloud-user-data", default=None, help="CloudShell WebView2 user-data directory")
    parser.add_argument("--cloud-log-file", default=None, help="CloudShell log file path")
    parser.add_argument("--cloud-devtools", action="store_true", help="Open WebView2 DevTools when launching CloudShell")
    parser.add_argument("--cloud-debug-port", type=int, default=None, help="Enable WebView2 remote debugging port")
    parser.add_argument("--cloud-disable-webgl2", action="store_true", help="Disable WebGL2 inside CloudShell (optional compatibility switch)")
    parser.add_argument(
        "--cloud-hide-floating-ball",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Auto-hide cloud gaming floating ball & latency badge with click-through during background/automation (default: enabled)",
    )
    parser.add_argument("--cloud-inject", action="append", default=None, help="Repeatable JS file injected into CloudShell on document creation")
    parser.add_argument("--cloud-auto-launch", action="store_true", help="Automatically launch azp-cloud.exe if window is not running")
    parser.add_argument("--cloud-camera-scale", type=float, default=None, help="Multiplier for relative 3D camera movement in cloud mode (default 1.0)")
