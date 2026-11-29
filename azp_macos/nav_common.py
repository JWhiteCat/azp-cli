"""Shared navigation constants, angle math, stop-reason parsing, and key-hold helpers."""

from __future__ import annotations

import time
from contextlib import ExitStack
from typing import Any, Dict, Optional, Sequence

from . import input_ctl
from .bridge import BridgeClient

# Empirically calibrated on WellLink Web Cloud Game (+1800px = +165 deg -> ~10.8 px/deg)
DEFAULT_YAW_PX_PER_DEG = 10.8

# Canonical 1920x1080 minimap geometry (also referenced by azp_macos/navmesh.py)
MM_CX = 143
MM_CY = 121
MM_R = 86


def shortest_angle_delta(current_deg: float, target_deg: float) -> float:
    """Return signed turn angle in (-180, 180] (+ means turn clockwise/right)."""
    return ((target_deg - current_deg + 180.0) % 360.0) - 180.0


def action_stop_reason(result: Dict[str, Any], fallback: str = "action_failed") -> Optional[str]:
    """Read the failure reported by a navigation or gameplay action."""
    if result.get("aborted"):
        return str(result.get("stop_reason") or "user_takeover")
    if result.get("aborted_hazard"):
        return "hazard_vignette"
    if result.get("error"):
        return str(result["error"])
    if result.get("interrupted"):
        return "non_world_hud"
    hud = result.get("hud_after") or result.get("hud") or {}
    if hud.get("hazard_vignette"):
        return "hazard_vignette"
    if hud.get("in_world_hud") is False:
        return "non_world_hud"
    if result.get("ok") is False:
        landing = result.get("landed") or {}
        return str(result.get("stop_reason") or landing.get("error") or fallback)
    return None


def _hold_keys(client: BridgeClient, keys: Sequence[str], sec: float, abort_fn=None) -> bool:
    """Hold keys with bounded cancellation checks and release every pressed key."""
    with ExitStack() as cleanup:
        if abort_fn is not None and abort_fn():
            return False
        if sec <= 0:
            return True
        for key in keys:
            input_ctl.key_down(client, key)
            cleanup.callback(input_ctl.key_up, client, key)
        deadline = time.monotonic() + max(0.0, sec)
        while time.monotonic() < deadline:
            if abort_fn is not None and abort_fn():
                return False
            time.sleep(min(0.03, max(0.0, deadline - time.monotonic())))
        return True
