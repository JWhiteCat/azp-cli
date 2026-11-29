"""macOS CoreGraphics HID idle and Launch Services foreground probes."""

from __future__ import annotations

import ctypes
import re
import subprocess
import sys
import time
from functools import lru_cache
from typing import Any, Dict, Optional, Tuple

from .bridge import BridgeClient

CHROME_BUNDLE_IDS = frozenset({
    "com.google.Chrome",
    "com.google.Chrome.canary",
    "org.chromium.Chromium",
    "com.microsoft.edgemac",
    "com.brave.Browser",
})


@lru_cache(maxsize=1)
def _system_idle_function() -> Any:
    if sys.platform != "darwin":
        return None
    try:
        core_graphics = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        function = core_graphics.CGEventSourceSecondsSinceLastEventType
        function.argtypes = (ctypes.c_int32, ctypes.c_uint32)
        function.restype = ctypes.c_double
        return function
    except (OSError, AttributeError):
        return None


def system_user_idle_sec() -> Optional[float]:
    """Read real macOS HID idle time independently of Chrome's focus emulation."""
    function = _system_idle_function()
    if function is None:
        return None
    # kCGEventSourceStateHIDSystemState, kCGAnyInputEventType.
    return max(0.0, float(function(1, 0xFFFFFFFF)))


_front_app_cache: Tuple[float, Optional[str]] = (float("-inf"), None)


def frontmost_bundle_id() -> Optional[str]:
    """Read the macOS front app through Launch Services without Automation access."""
    global _front_app_cache
    now = time.monotonic()
    if now - _front_app_cache[0] < 0.25:
        return _front_app_cache[1]
    bundle_id = None
    if sys.platform == "darwin":
        try:
            front = subprocess.run(
                ["/usr/bin/lsappinfo", "front"],
                capture_output=True,
                text=True,
                check=True,
                timeout=1.0,
            ).stdout.strip()
            details = subprocess.run(
                ["/usr/bin/lsappinfo", "info", "-only", "bundleID", front],
                capture_output=True,
                text=True,
                check=True,
                timeout=1.0,
            ).stdout
            match = re.search(r'"CFBundleIdentifier"\s*=\s*"([^\"]+)"', details)
            if match:
                bundle_id = match.group(1)
        except (OSError, subprocess.SubprocessError):
            pass
    _front_app_cache = (now, bundle_id)
    return bundle_id


_ORIG_FRONTMOST_BUNDLE_ID = frontmost_bundle_id


def _resolve_frontmost_bundle_id() -> Optional[str]:
    facade = sys.modules.get("azp_macos.web_win")
    if facade is not None:
        facade_fn = getattr(facade, "frontmost_bundle_id", _ORIG_FRONTMOST_BUNDLE_ID)
        if facade_fn is not _ORIG_FRONTMOST_BUNDLE_ID:
            return facade_fn()
    return frontmost_bundle_id()


def is_game_foreground(client: BridgeClient, page: Optional[Dict[str, Any]] = None) -> bool:
    """Check physical foreground state independently of CDP focus emulation."""
    state = page or client.eval("({visibility: document.visibilityState, has_focus: document.hasFocus()})")
    if state.get("visibility") != "visible":
        return False
    if sys.platform == "darwin":
        bundle_id = _resolve_frontmost_bundle_id()
        if bundle_id is not None:
            return bundle_id in CHROME_BUNDLE_IDS
    return bool(state.get("has_focus"))
