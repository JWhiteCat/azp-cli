"""Backwards-compatible re-export shim for ``azp.coords``."""

from __future__ import annotations

from azp.coords import (
    JOURNAL_MILESTONE_X,
    JOURNAL_TABS,
    KIBO_WHEEL_SLOTS,
    MOUNT_WHEEL_SLOTS,
    REF_ASPECT,
    REF_H,
    REF_W,
    TOP_HUD_RED_DOTS,
    UI_POINTS,
    CanvasGeometry,
    infer_anchor,
)

__all__ = [
    "CanvasGeometry",
    "JOURNAL_MILESTONE_X",
    "JOURNAL_TABS",
    "KIBO_WHEEL_SLOTS",
    "MOUNT_WHEEL_SLOTS",
    "REF_ASPECT",
    "REF_H",
    "REF_W",
    "TOP_HUD_RED_DOTS",
    "UI_POINTS",
    "infer_anchor",
]
