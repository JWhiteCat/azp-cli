"""Anchor-aware responsive coordinate mapping for Azur Promilia.

Canonical design coordinates are calibrated at 1920x1080 (16:9).
On web cloud gaming, Chrome viewports often have non-16:9 aspect ratios (e.g.
1920x886 on a MacBook window). Unity's CanvasScaler scales HUD elements by
`scale = H / 1080` when wider than 16:9 (or `W / 1920` when taller than 16:9)
and anchors each UI group to its edge/corner/center.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Tuple

REF_W = 1920.0
REF_H = 1080.0
REF_ASPECT = REF_W / REF_H


@dataclass(frozen=True)
class CanvasGeometry:
    """Native <canvas> pixel size and its CSS viewport bounding rect."""

    width: int
    height: int
    rect_x: float
    rect_y: float
    rect_w: float
    rect_h: float
    dpr: float = 1.0

    @property
    def ui_scale(self) -> float:
        if self.width <= 0 or self.height <= 0:
            return 1.0
        aspect = self.width / float(self.height)
        if aspect >= REF_ASPECT:
            return self.height / REF_H
        return self.width / REF_W

    def map_point(self, x1080: float, y1080: float, anchor: str = "auto") -> Tuple[float, float]:
        """Map canonical 1920x1080 coordinates into current native canvas pixels."""
        if anchor == "auto":
            anchor = infer_anchor(x1080, y1080)
        if anchor == "stretch":
            return (x1080 * self.width / REF_W, y1080 * self.height / REF_H)

        s = self.ui_scale
        w, h = float(self.width), float(self.height)

        if anchor in ("tl", "ml", "bl", "left"):
            gx = x1080 * s
        elif anchor in ("tr", "mr", "br", "right"):
            gx = w - (REF_W - x1080) * s
        else:
            gx = w * 0.5 + (x1080 - REF_W * 0.5) * s

        if anchor in ("tl", "tc", "tr", "top"):
            gy = y1080 * s
        elif anchor in ("bl", "bc", "br", "bottom"):
            gy = h - (REF_H - y1080) * s
        else:
            gy = h * 0.5 + (y1080 - REF_H * 0.5) * s

        return (gx, gy)

    def map_box(
        self, x1: float, y1: float, x2: float, y2: float, anchor: str = "auto"
    ) -> Tuple[int, int, int, int]:
        """Map a canonical 1920x1080 bounding box into clamped integer canvas pixels."""
        if anchor == "auto":
            anchor = infer_anchor((x1 + x2) * 0.5, (y1 + y2) * 0.5)
        gx1, gy1 = self.map_point(x1, y1, anchor=anchor)
        gx2, gy2 = self.map_point(x2, y2, anchor=anchor)
        ix1 = max(0, min(self.width, int(round(min(gx1, gx2)))))
        iy1 = max(0, min(self.height, int(round(min(gy1, gy2)))))
        ix2 = max(0, min(self.width, int(round(max(gx1, gx2)))))
        iy2 = max(0, min(self.height, int(round(max(gy1, gy2)))))
        return (ix1, iy1, ix2, iy2)

    def canvas_to_css(self, gx: float, gy: float) -> Tuple[float, float]:
        """Convert native canvas pixel coordinates into CSS viewport coords for CDP."""
        vx = self.rect_x + (gx / float(self.width)) * self.rect_w
        vy = self.rect_y + (gy / float(self.height)) * self.rect_h
        return (vx, vy)

    def ref_to_css(self, x1080: float, y1080: float, anchor: str = "auto") -> Tuple[float, float]:
        gx, gy = self.map_point(x1080, y1080, anchor=anchor)
        return self.canvas_to_css(gx, gy)


def infer_anchor(x1080: float, y1080: float) -> str:
    """Heuristically pick the nearest Unity UI anchor for a 1920x1080 coordinate."""
    if x1080 < 480:
        h_part = "l"
    elif x1080 > 1440:
        h_part = "r"
    else:
        h_part = "c"

    if y1080 < 270:
        v_part = "t"
    elif y1080 > 810:
        v_part = "b"
    else:
        v_part = "m"

    if v_part == "m" and h_part == "c":
        return "center"
    return f"{v_part}{h_part}"


# Canonical 1920x1080 Kibo Puzzle Wheel (hold Q)
KIBO_WHEEL_SLOTS: Dict[str, Tuple[int, int, str]] = {
    "fire": (960, 355, "center"),
    "earth": (805, 435, "center"),
    "grass": (1115, 435, "center"),
    "ice": (650, 515, "center"),
    "water": (960, 515, "center"),
    "thunder": (1270, 515, "center"),
    "light": (805, 600, "center"),
}

# Canonical 1920x1080 Mount Wheel (hold T)
MOUNT_WHEEL_SLOTS: Dict[str, Tuple[int, int, str]] = {
    "bird": (960, 290, "center"),
    "wolf": (1140, 345, "center"),
    "snack_bag": (560, 720, "center"),
}

# Canonical 1920x1080 Y (星之旅录) tabs & milestones
JOURNAL_TABS: Dict[str, Tuple[int, int, str]] = {
    "main": (230, 175, "tl"),
    "home": (230, 290, "tl"),
    "adventure": (230, 390, "ml"),
    "companion": (230, 485, "ml"),
    "trial": (230, 575, "ml"),
}
JOURNAL_MILESTONE_X = (590, 780, 975, 1170, 1365)

# Canonical 1920x1080 UI coordinates with explicit anchors: (x, y, anchor)
UI_POINTS: Dict[str, Tuple[int, int, str]] = {
    # Global
    "dismiss": (960, 920, "bc"),
    "dismiss_low": (960, 950, "bc"),
    "panel_close": (1865, 50, "tr"),
    "map_close": (1876, 46, "tr"),
    # Universal white confirm modal (离开家园 / 修复建筑)
    "modal_confirm": (1245, 660, "center"),
    "modal_cancel": (950, 660, "center"),
    # Anomaly / Revive / Tutorial / Facility Build
    "revive_btn": (945, 795, "center"),
    "tutorial_close": (960, 865, "bc"),
    "facility_build": (1570, 885, "br"),
    "floating_tip": (840, 210, "tc"),
    # Home Ranch (H -> G -> 建筑管理 -> 一键收取)
    "home_building_mgr": (180, 730, "bl"),
    "home_harvest_all": (105, 895, "bl"),
    "home_harvest_close": (1855, 245, "tr"),
    # Map (M) & World Map
    "world_map": (1810, 950, "br"),
    "zone_charlulu": (800, 680, "center"),
    "zone_sprout_valley": (910, 440, "center"),
    "explore_progress": (1850, 815, "br"),
    "valley_treasure": (1200, 795, "center"),
    "valley_claim_lv1": (1380, 415, "center"),
    "teleport_btn": (1670, 1000, "br"),
    # F1 Events
    "f1_star_journal_tab": (165, 890, "bl"),
    "f1_star_journal_claim": (1430, 680, "center"),
    # F2 Travelogue BP
    "bp_claim_all": (1740, 860, "br"),
    "bp_rewards_tab": (815, 1030, "bc"),
    # F5 Daily Activity
    "daily_row1_claim": (1680, 235, "tr"),
    "daily_chest_20": (800, 990, "bc"),
    "daily_chest_40": (1010, 990, "bc"),
    "daily_chest_60": (1215, 990, "bc"),
    "daily_chest_80": (1425, 990, "bc"),
    "daily_chest_100": (1635, 990, "bc"),
    # Y Star Journal
    "journal_row1": (680, 195, "tc"),
    # Esc Codex (星临图志 -> 调查奖励)
    "esc_codex": (1345, 990, "bc"),
    "codex_claim": (1835, 995, "br"),
    # Zuzanka Ladder
    "zuzanka_start": (1585, 910, "br"),
    "zuzanka_retry": (1135, 845, "bc"),
    "zuzanka_exit": (770, 845, "bc"),
    # Quest Journal (J) & Quest Dialog / Handover
    "quest_tab_main": (750, 984, "bc"),
    "quest_tab_companion": (970, 984, "bc"),
    "quest_tab_side": (1110, 984, "bc"),
    "quest_tab_event": (1250, 984, "bc"),
    "quest_map_pin_btn": (1312, 822, "br"),
    "quest_track_btn": (1485, 822, "br"),
    "map_quest_goto_btn": (1560, 1005, "br"),
    "dialog_skip_btn": (1824, 45, "tr"),
    "dialog_skip_no_remind": (890, 555, "center"),
    "handover_submit_btn": (1598, 915, "br"),
    "time_adjust_confirm_btn": (1090, 718, "center"),
    "photo_shutter_btn": (1760, 540, "mr"),
    "photo_save_btn": (1480, 978, "br"),
    "photo_return_btn": (1870, 46, "tr"),
    "map_unaccepted_track_btn": (1675, 1005, "br"),
}

# Top HUD red-dot icon centers in 1920x1080: (x, y, anchor)
# Empirically calibrated on cloud game (72px top-right pitch!)
TOP_HUD_RED_DOTS: Dict[str, Tuple[int, int, str]] = {
    "esc": (69, 29, "tl"),
    "y": (1293, 36, "tr"),
    "f1": (1365, 36, "tr"),
    "f2": (1437, 36, "tr"),
    "f3": (1509, 36, "tr"),
    "f4": (1581, 36, "tr"),
    "f5": (1653, 36, "tr"),
    "f6": (1725, 36, "tr"),
    "p": (1797, 36, "tr"),
    "c": (1869, 36, "tr"),
}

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
