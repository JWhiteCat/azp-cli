"""Pure configuration, URL preset resolution, and executable discovery for AZP CloudShell.

Zero Win32 runtime side effects: safe to import offline or on non-Windows platforms.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .cloud_protocol import DEFAULT_MAX_REL_STEP

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

WINDOW_CLASS = "Azp.CloudShell"
DEFAULT_TITLE = "AZP CloudShell"
DEFAULT_WIDTH = 1280
DEFAULT_HEIGHT = 720
LOGICAL_WIDTH = 1920
LOGICAL_HEIGHT = 1080

# Official & third-party cloud gaming web client presets
URL_PRESETS: Dict[str, str] = {
    "manjuu": "https://azurpromilia.manjuu.com/cloudgame",
    "manjuu-alt": "https://azurpromilia.manjuu.com/cloud/",
    "163": "https://cg.163.com",
    "netease": "https://cg.163.com",
}
DEFAULT_URL_PRESET = "manjuu"
DEFAULT_URL = URL_PRESETS[DEFAULT_URL_PRESET]

# Default executable search paths (relative to repo root)
EXE_CANDIDATE_RELPATHS: Tuple[str, ...] = (
    os.path.join("CloudShell", "dist", "azp-cloud.exe"),
    os.path.join("CloudShell", "build", "bin", "RelWithDebInfo", "azp-cloud.exe"),
    os.path.join("CloudShell", "build", "bin", "Release", "azp-cloud.exe"),
    os.path.join("bin", "azp-cloud.exe"),
)

# Camera steering calibration defaults (inspired by MaaEnd CloudWeb + LSXY 6.35 px/deg)
DEFAULT_CAMERA_PX_PER_DEG = 6.35
DEFAULT_REL_STEP_DELAY = 0.012


def normalize_backend_name(name: Optional[str]) -> str:
    """Normalize backend CLI/env names, mapping cloud_web/cloudweb/cloud-web -> cloud."""
    raw = (name or "pc").strip().lower()
    if raw in ("cloud", "cloud_web", "cloudweb", "cloud-web", "cloudshell"):
        return "cloud"
    if raw == "pc":
        return raw
    raise ValueError(f"Unsupported backend {name!r}. Expected one of: pc, cloud (aliases: cloud_web, cloudweb).")


def resolve_url(url_or_preset: Optional[str]) -> str:
    """Resolve a preset name (manjuu, manjuu-alt, 163) or explicit http(s)/file URL."""
    if url_or_preset is None:
        return DEFAULT_URL
    val = str(url_or_preset).strip()
    if not val:
        return DEFAULT_URL
    low = val.lower()
    if low in URL_PRESETS:
        return URL_PRESETS[low]
    if low.startswith(("http://", "https://", "file://")):
        return val
    presets_str = ", ".join(sorted(URL_PRESETS.keys()))
    raise ValueError(f"Unknown cloud URL or preset {url_or_preset!r}. Use http(s)://, file://, or a preset: {presets_str}")


def find_cloud_exe(explicit_path: Optional[str] = None, repo_root: Optional[str] = None) -> Optional[str]:
    """Locate `azp-cloud.exe` following the canonical precedence order."""
    candidates: List[str] = []
    if explicit_path:
        candidates.append(explicit_path)
    env_exe = os.environ.get("AZP_CLOUD_EXE")
    if env_exe:
        candidates.append(env_exe)

    root = os.path.abspath(repo_root or ROOT_DIR)
    for rel in EXE_CANDIDATE_RELPATHS:
        candidates.append(os.path.join(root, rel))

    for path in candidates:
        expanded = os.path.abspath(os.path.expanduser(path))
        if os.path.isfile(expanded):
            return expanded
    return None


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: Optional[int]) -> Optional[int]:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return int(raw.strip())


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return float(raw.strip())


@dataclass
class CloudConfig:
    """Configuration for launching and controlling `azp-cloud.exe`."""

    exe: Optional[str] = None
    url: str = DEFAULT_URL
    width: int = DEFAULT_WIDTH
    height: int = DEFAULT_HEIGHT
    title: str = DEFAULT_TITLE
    window_class: str = WINDOW_CLASS
    user_data_dir: Optional[str] = None
    log_file: Optional[str] = None
    inject: Tuple[str, ...] = field(default_factory=tuple)
    devtools: bool = False
    debug_port: Optional[int] = None
    disable_webgl2: bool = False
    hide_floating_ball: bool = True
    auto_launch: bool = False
    camera_px_per_deg: float = DEFAULT_CAMERA_PX_PER_DEG
    camera_scale: float = 1.0
    max_rel_step: int = DEFAULT_MAX_REL_STEP
    rel_step_delay: float = DEFAULT_REL_STEP_DELAY
    repo_root: str = ROOT_DIR

    def __post_init__(self) -> None:
        self.url = resolve_url(self.url)
        self.width = max(320, int(self.width))
        self.height = max(180, int(self.height))
        self.title = str(self.title or DEFAULT_TITLE)
        self.window_class = str(self.window_class or WINDOW_CLASS)
        if not self.user_data_dir:
            self.user_data_dir = os.path.join(self.repo_root, "cache", "cloud-shell", "WebView2")
        if not self.log_file:
            self.log_file = os.path.join(self.repo_root, "cache", "cloud-shell", "cloud-shell.log")
        self.inject = tuple(str(p) for p in self.inject if p)

    @classmethod
    def from_env(cls, **overrides) -> "CloudConfig":
        """Build a CloudConfig populated from `AZP_CLOUD_*` env vars with explicit overrides."""
        base: Dict[str, object] = {
            "exe": os.environ.get("AZP_CLOUD_EXE") or None,
            "url": os.environ.get("AZP_CLOUD_URL") or DEFAULT_URL,
            "width": _env_int("AZP_CLOUD_WIDTH", DEFAULT_WIDTH) or DEFAULT_WIDTH,
            "height": _env_int("AZP_CLOUD_HEIGHT", DEFAULT_HEIGHT) or DEFAULT_HEIGHT,
            "title": os.environ.get("AZP_CLOUD_TITLE") or DEFAULT_TITLE,
            "user_data_dir": os.environ.get("AZP_CLOUD_USER_DATA") or None,
            "log_file": os.environ.get("AZP_CLOUD_LOG_FILE") or None,
            "devtools": _env_bool("AZP_CLOUD_DEVTOOLS", False),
            "debug_port": _env_int("AZP_CLOUD_DEBUG_PORT", None),
            "disable_webgl2": _env_bool("AZP_CLOUD_DISABLE_WEBGL2", False),
            "hide_floating_ball": _env_bool("AZP_CLOUD_HIDE_FLOATING_BALL", True),
            "auto_launch": _env_bool("AZP_CLOUD_AUTO_LAUNCH", False),
            "camera_scale": _env_float("AZP_CLOUD_CAMERA_SCALE", 1.0),
        }
        for k, v in overrides.items():
            if v is not None:
                base[k] = v
        return cls(**base)  # type: ignore[arg-type]

    def resolve_exe(self) -> Optional[str]:
        return find_cloud_exe(explicit_path=self.exe, repo_root=self.repo_root)

    def build_cli_args(self, exe_path: Optional[str] = None) -> List[str]:
        """Construct the exact command-line invocation for `azp-cloud.exe`."""
        exe = exe_path or self.resolve_exe() or "azp-cloud.exe"
        args: List[str] = [
            exe,
            "--url",
            self.url,
            "--width",
            str(self.width),
            "--height",
            str(self.height),
            "--title",
            self.title,
            "--user-data-dir",
            os.path.abspath(str(self.user_data_dir)),
            "--log-file",
            os.path.abspath(str(self.log_file)),
        ]
        for script_path in self.inject:
            args.extend(["--inject", os.path.abspath(script_path)])
        if self.devtools:
            args.append("--devtools")
        if self.debug_port is not None:
            args.extend(["--debug-port", str(int(self.debug_port))])
        if self.disable_webgl2:
            args.append("--disable-webgl2")
        if self.hide_floating_ball:
            args.append("--hide-floating-ball")
        return args


__all__ = [
    "CloudConfig",
    "DEFAULT_CAMERA_PX_PER_DEG",
    "DEFAULT_HEIGHT",
    "DEFAULT_MAX_REL_STEP",
    "DEFAULT_REL_STEP_DELAY",
    "DEFAULT_TITLE",
    "DEFAULT_URL",
    "DEFAULT_URL_PRESET",
    "DEFAULT_WIDTH",
    "EXE_CANDIDATE_RELPATHS",
    "LOGICAL_HEIGHT",
    "LOGICAL_WIDTH",
    "ROOT_DIR",
    "URL_PRESETS",
    "WINDOW_CLASS",
    "find_cloud_exe",
    "normalize_backend_name",
    "resolve_url",
]
