"""Windows live anomaly recovery executor for AzurPromilia."""
from __future__ import annotations

import time
from typing import Callable, Dict, Optional

from . import input_ctl as ctl
from .screen_semantics import detect_screen_anomaly
from .win import capture_client, focus_game


def recover_anomaly(
    auto_confirm_repair: bool = False,
    dry_run: bool = False,
    frame_path: Optional[str] = None,
    *,
    detect_anomaly_fn: Callable[..., Dict[str, object]] = detect_screen_anomaly,
) -> Dict[str, object]:
    """Detect anomalous screens and optionally execute the safe recovery action live."""
    if frame_path is not None:
        det = detect_anomaly_fn(frame_path, use_ocr=True)
        return {"ok": True, "dry_run": True, "detected": det, "executed": None}

    gw = focus_game()
    img = capture_client(gw=gw)
    det = detect_anomaly_fn(img, use_ocr=True)
    kind = str(det["anomaly"])
    action = str(det["action"])
    if dry_run or kind in ("normal", "loading"):
        return {"ok": True, "dry_run": dry_run, "detected": det, "executed": None}

    executed = None
    if kind == "revive":
        ctl.mouse_click_client(945, 795, gw=gw)
        time.sleep(6.0)
        executed = "clicked_revive"
    elif kind == "tutorial_modal":
        if action == "page_and_close_tutorial":
            for _ in range(3):
                ctl.tap("d", hold=0.06, after=0.45)
        ctl.mouse_click_client(960, 865, gw=gw)
        time.sleep(0.7)
        executed = "closed_tutorial"
    elif kind == "confirm_dialog":
        mat = det.get("materials")
        if action == "confirm" and (auto_confirm_repair or mat is None):
            ctl.mouse_click_client(1258, 676, gw=gw)
            time.sleep(2.5)
            executed = "confirmed_dialog"
        else:
            ctl.mouse_click_client(950, 676, gw=gw)
            time.sleep(0.5)
            executed = "cancelled_dialog"
    elif kind == "build_panel":
        if action == "build" and auto_confirm_repair:
            ctl.mouse_click_client(1570, 888, gw=gw)
            time.sleep(3.0)
            ctl.mouse_click_client(1865, 50, gw=gw)
            executed = "built_and_closed"
        else:
            ctl.mouse_click_client(1865, 50, gw=gw)
            executed = "closed_build_panel"
        time.sleep(0.5)
    elif kind == "floating_tip":
        ctl.mouse_click_client(840, 210, gw=gw)
        time.sleep(0.35)
        ctl.mouse_click_client(960, 920, gw=gw)
        executed = "dismissed_tip"

    return {"ok": True, "dry_run": False, "detected": det, "executed": executed}


__all__ = ["recover_anomaly"]
