"""Reward claiming and Booster Facility construction actions for AzurPromilia."""
from __future__ import annotations

import time
from typing import Dict, List

from . import input_ctl as ctl
from . import vision
from .win import capture_client, focus_game

# 1920x1080 Y (星之旅录) tab coordinates and bottom milestone orbs (50/120/190/220/260)
JOURNAL_TABS: Dict[str, tuple[int, int]] = {
    "main": (230, 175),       # 星轨旅录
    "home": (230, 290),       # 筑梦据点
    "adventure": (230, 390),  # 大冒险家
    "companion": (230, 485),  # 旅伴手记
    "trial": (230, 575),      # 试炼之路
}
JOURNAL_MILESTONE_X = (590, 780, 975, 1170, 1365)


def dismiss_reward(clicks: int = 2, interval: float = 0.7) -> Dict[str, object]:
    """Dismiss full-screen reward popups by clicking lower-center blank area."""
    gw = focus_game()
    for i in range(clicks):
        ctl.mouse_click_client(960, 920, gw=gw)
        if i + 1 < clicks:
            time.sleep(interval)
    return {"ok": True, "clicks": clicks}


def claim_valley_treasure(lv_clicks: int = 2, scroll_pages: int = 1) -> Dict[str, object]:
    """Open M -> 探索度 (1850, 815) -> 山谷秘藏 (1200, 801) -> claim unlocked milestone rewards.

    Clicks the left-hand level badge column (x=1390) across visible rows (y=415, 585, 760, 935)
    without opening reward item tooltips (x>=1520), then scrolls down over (1450, 650) to claim
    higher levels (Lv.6+) that sit below the initial viewport.
    """
    gw = focus_game()
    ctl.tap("m", hold=0.06, after=1.0)
    ctl.mouse_click_client(1850, 815, gw=gw)
    time.sleep(0.9)
    ctl.mouse_click_client(1200, 801, gw=gw)
    time.sleep(0.9)
    row_ys = (415, 585, 760, 935)
    for page in range(max(1, scroll_pages + 1)):
        if page > 0:
            # Focus scroll container and wheel down to reveal Lv.6+ rows
            ctl.mouse_click_client(1450, 650, gw=gw)
            time.sleep(0.15)
            for _ in range(18):
                ctl.mouse_scroll(-12, x=1450, y=650, gw=gw)
                time.sleep(0.06)
            time.sleep(0.35)
        ys = row_ys if page == 0 else (415, 600, 760)
        for _ in range(max(1, lv_clicks)):
            for ry in ys:
                ctl.mouse_click_client(1390, ry, gw=gw)
                time.sleep(0.65)
                ctl.mouse_click_client(960, 950, gw=gw)
                time.sleep(0.4)
    ctl.mouse_click_client(1865, 55, gw=gw)
    time.sleep(0.55)
    for _ in range(2):
        ctl.tap("esc", hold=0.06, after=0.55)
    return {"ok": True, "panel": "valley_treasure", "clicks": lv_clicks, "scroll_pages": scroll_pages}


def claim_journal_rewards(
    tabs: tuple[str, ...] = ("home", "adventure", "companion", "trial"),
    clicks_per_tab: int = 2,
    claim_milestones: bool = True,
) -> Dict[str, object]:
    """Open Y (星之旅录), sweep completed top-row tasks across tabs, and claim unlocked point milestone orbs."""
    gw = focus_game()
    ctl.tap("y", hold=0.06, after=1.0)
    visited: List[str] = []
    for name in tabs:
        key = name.lower().strip()
        if key not in JOURNAL_TABS:
            continue
        tx, ty = JOURNAL_TABS[key]
        ctl.mouse_click_client(tx, ty, gw=gw)
        time.sleep(0.65)
        visited.append(key)
        for _ in range(max(1, clicks_per_tab)):
            # Completed tasks automatically sort to Row 1 (680, 195)
            ctl.mouse_click_client(680, 195, gw=gw)
            time.sleep(0.65)
            ctl.mouse_click_client(960, 950, gw=gw)
            time.sleep(0.45)
    if claim_milestones:
        for mx in JOURNAL_MILESTONE_X:
            ctl.mouse_click_client(mx, 955, gw=gw)
            time.sleep(0.55)
            ctl.mouse_click_client(960, 950, gw=gw)
            time.sleep(0.35)
    ctl.tap("esc", hold=0.06, after=0.6)
    return {"ok": True, "panel": "y_star_journal", "tabs": visited, "milestones": claim_milestones}


def claim_event_rewards(journal_clicks: int = 2) -> Dict[str, object]:
    """Open F1 (活动) -> 星临旅记 (165, 890) -> claim available rewards safely (avoids shifting 前往 rows)."""
    gw = focus_game()
    ctl.tap("f1", hold=0.06, after=1.1)
    ctl.mouse_click_client(165, 890, gw=gw)
    time.sleep(0.8)
    for _ in range(journal_clicks):
        ctl.mouse_click_client(1430, 680, gw=gw)
        time.sleep(0.7)
        ctl.mouse_click_client(960, 920, gw=gw)
        time.sleep(0.45)
    ctl.tap("esc", hold=0.06, after=0.6)
    return {"ok": True, "panel": "f1_star_journal"}


def claim_daily_activity(task_clicks: int = 4) -> Dict[str, object]:
    """Open F5 (日常活跃), claim completed daily tasks and unlocked milestone chests (20..100)."""
    gw = focus_game()
    ctl.tap("f5", hold=0.06, after=1.5)
    # Claim top-slot completed daily tasks (completed items shift up into row 1)
    for _ in range(task_clicks):
        ctl.mouse_click_client(1680, 235, gw=gw)
        time.sleep(0.45)
    # Claim milestone chests at 20, 40, 60, 80, 100
    for cx in (800, 1010, 1215, 1425, 1635):
        ctl.mouse_click_client(cx, 990, gw=gw)
        time.sleep(0.65)
        ctl.mouse_click_client(960, 920, gw=gw)
        time.sleep(0.35)
    ctl.tap("esc", hold=0.06, after=0.6)
    return {"ok": True, "panel": "f5_daily"}


def claim_travelogue_bp() -> Dict[str, object]:
    """Open F2 (普罗米利亚游记), click 一键领取 on both 任务 and 奖励 tabs."""
    gw = focus_game()
    ctl.tap("f2", hold=0.06, after=1.0)
    ctl.mouse_click_client(1740, 860, gw=gw)
    time.sleep(0.8)
    ctl.mouse_click_client(960, 920, gw=gw)
    time.sleep(0.5)
    ctl.mouse_click_client(815, 1030, gw=gw)
    time.sleep(0.8)
    ctl.mouse_click_client(1740, 860, gw=gw)
    time.sleep(0.8)
    ctl.mouse_click_client(960, 920, gw=gw)
    time.sleep(0.5)
    ctl.tap("esc", hold=0.06, after=0.6)
    return {"ok": True, "panel": "f2_travelogue"}


def claim_codex_rewards(clicks: int = 3) -> Dict[str, object]:
    """Open Esc -> 星临图志 (1345, 990) -> 调查奖励 (1835, 995) and claim star-level Codex rewards."""
    gw = focus_game()
    ctl.tap("esc", hold=0.06, after=0.9)
    ctl.mouse_click_client(1345, 990, gw=gw)
    time.sleep(1.1)
    for _ in range(max(1, clicks)):
        ctl.mouse_click_client(1835, 995, gw=gw)
        time.sleep(0.8)
        ctl.mouse_click_client(960, 950, gw=gw)
        time.sleep(0.5)
    ctl.mouse_click_client(1865, 50, gw=gw)
    time.sleep(0.6)
    ctl.tap("esc", hold=0.06, after=0.5)
    return {"ok": True, "panel": "codex_investigation", "clicks": clicks}


def build_booster_facility(wait_after: float = 4.2) -> Dict[str, object]:
    """Interact with a nearby Booster Facility (增效设施): handles both white repair modal and side build panel.

    Works both from open-world (taps F first) and when the modal/panel is already open (e.g. after goto-bearing).
    """
    gw = focus_game()
    img = capture_client(gw=gw)
    hud = vision.check_hud_state(img)
    if hud["in_world_hud"]:
        # Retry F up to 3 times if a nearby gatherable (e.g. 灌木) occupies slot #1 above 建造
        for _ in range(3):
            ctl.tap("f", hold=0.06, after=1.15)
            img = capture_client(gw=gw)
            hud = vision.check_hud_state(img)
            if not hud["in_world_hud"] or not hud["has_interact_f"]:
                break

    if vision.is_confirm_dialog(img):
        ctl.mouse_click_client(1245, 660, gw=gw)
        time.sleep(wait_after)
        dismiss_reward(clicks=2, interval=0.5)
        return {"ok": True, "mode": "repair_modal"}
    if not hud["in_world_hud"] and not hud["loading"]:
        # Right-hand 建造增效设施 parchment card: click 建造 (1570, 885), wait for cutscene, dismiss & Esc
        ctl.mouse_click_client(1570, 885, gw=gw)
        time.sleep(wait_after)
        ctl.mouse_click_client(960, 950, gw=gw)
        time.sleep(0.6)
        ctl.tap("esc", hold=0.06, after=0.5)
        return {"ok": True, "mode": "build_panel"}
    return {"ok": False, "mode": "no_dialog", "hud": hud}


__all__ = [
    "JOURNAL_MILESTONE_X",
    "JOURNAL_TABS",
    "build_booster_facility",
    "claim_codex_rewards",
    "claim_daily_activity",
    "claim_event_rewards",
    "claim_journal_rewards",
    "claim_travelogue_bp",
    "claim_valley_treasure",
    "dismiss_reward",
]
