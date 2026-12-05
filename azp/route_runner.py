"""Closed-loop AzurAssistant-compatible route runner (teleport, coordinate travel, auto-pickup).

Supports both Windows PC (``--backend pc``) and built-in CloudShell (``--backend cloud``) via
``azp.input_ctl`` / ``azp.win`` / ``azp.actions``, plus optional physical-input yield via ``azp.coop``.
"""
from __future__ import annotations

import math
import sys
import time
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import actions, backend, ocr_tpl, vision, world_ops
from . import input_ctl as ctl
from .route_atlas import RouteAtlasLocator, SimilarityTransform
from .route_schema import (
    AtlasMap,
    RouteDefinition,
    load_atlas_catalog,
    load_route_file,
)
from .win import capture_client, focus_game

# Calibrated 1920x1080 world-overview region centers (used as OCR fallback)
WORLD_REGION_FALLBACKS: Dict[str, Tuple[int, int]] = {
    "200000": (800, 680),   # 夏露露村
    "100000": (910, 440),   # 新芽山谷
    "101000": (1160, 480),  # 弗利斯城邦
}

# Safe drag start origins on 1920x1080 local map (away from fixed edge UI)
_MAP_DRAG_ORIGINS: Tuple[Tuple[int, int], ...] = (
    (960, 540),
    (740, 480),
    (1160, 560),
    (860, 640),
)

# Categories skipped during automatic waypoint harvesting unless explicitly named by the route point
_SKIP_INTERACT_CATEGORIES = frozenset(
    {"npc", "built_facility", "star_vein", "photo_spot", "challenge", "quest"}
)

_TOOL_KEYWORDS = ("矿", "石", "岩", "木", "树", "砍", "采掘", "星结之辉", "尘石", "风铜", "闪锡", "空铁", "镜铁")


def shortest_angle_delta(target_deg: float, current_deg: float) -> float:
    """Signed angular delta in ``[-180, 180)`` from ``current_deg`` to ``target_deg``."""
    return (target_deg - current_deg + 180.0) % 360.0 - 180.0


def atlas_bearing(from_xy: Tuple[float, float], to_xy: Tuple[float, float]) -> float:
    """Compass bearing in degrees (0=North, 90=East, 180=South, 270=West) in atlas pixel coords."""
    dx = to_xy[0] - from_xy[0]
    dy = to_xy[1] - from_xy[1]
    return (math.degrees(math.atan2(dx, -dy)) + 360.0) % 360.0


def plan_map_drag(
    transform: SimilarityTransform,
    target_x: float,
    target_y: float,
    origin_idx: int = 0,
    *,
    viewport_w: int = 1920,
    viewport_h: int = 1080,
) -> Optional[Tuple[Tuple[int, int], Tuple[int, int]]]:
    """Plan a map-panning drag gesture ``((x1, y1), (x2, y2))`` to bring ``(target_x, target_y)`` into view.

    Returns ``None`` if the projected point is already inside the safe clickable region.
    """
    sx, sy = transform.unproject(target_x, target_y)
    safe_x1, safe_x2 = 160.0, float(viewport_w) - 240.0
    safe_y1, safe_y2 = 200.0, float(viewport_h) - 195.0
    if safe_x1 <= sx <= safe_x2 and safe_y1 <= sy <= safe_y2:
        return None

    cx = 0.5 * (safe_x1 + safe_x2)
    cy = 0.5 * (safe_y1 + safe_y2)
    dx = cx - sx
    dy = cy - sy
    dist = math.hypot(dx, dy)
    max_stroke = 560.0
    if dist > max_stroke:
        scale = max_stroke / dist
        dx *= scale
        dy *= scale

    ox, oy = _MAP_DRAG_ORIGINS[origin_idx % len(_MAP_DRAG_ORIGINS)]
    tx = int(round(max(120.0, min(viewport_w - 180.0, ox + dx))))
    ty = int(round(max(130.0, min(viewport_h - 150.0, oy + dy))))
    # Re-center origin if clamping shrunk the drag vector too much
    if math.hypot(tx - ox, ty - oy) < 40.0:
        ox = int(round(max(160.0, min(viewport_w - 220.0, cx - 0.5 * dx))))
        oy = int(round(max(160.0, min(viewport_h - 200.0, cy - 0.5 * dy))))
        tx = int(round(max(120.0, min(viewport_w - 180.0, ox + dx))))
        ty = int(round(max(130.0, min(viewport_h - 150.0, oy + dy))))
    return ((int(ox), int(oy)), (tx, ty))


def _normalize_label(text: str) -> str:
    return "".join(ch for ch in text if ch.isalnum())


def _find_ocr_text_in_roi(
    img,
    target_text: str,
    roi: Tuple[int, int, int, int],
    *,
    min_score: float = 0.45,
    upscale: int = 1,
) -> Optional[Tuple[float, float, str]]:
    """Search ``roi`` via RapidOCR for ``target_text`` (exact or normalized substring match).

    When ``upscale > 1``, crops and upscales ``roi`` before OCR so small 720p map drawer titles and
    overlap labels remain legible, then maps detected centers back to 1920x1080 coordinates.
    """
    if not ocr_tpl.is_ocr_available():
        return None
    if upscale > 1:
        import numpy as np
        from PIL import Image

        x1, y1, x2, y2 = roi
        arr1080 = vision.to_rgb_1080(img)
        crop = arr1080[max(0, y1) : min(1080, y2), max(0, x1) : min(1920, x2)]
        if crop.size == 0:
            return None
        up = np.asarray(
            Image.fromarray(crop).resize(
                (crop.shape[1] * upscale, crop.shape[0] * upscale),
                Image.Resampling.BICUBIC,
            ),
            dtype=np.uint8,
        )
        raw_ocr = ocr_tpl.get_ocr()(up)
        raw_lines = raw_ocr[0] if isinstance(raw_ocr, tuple) else raw_ocr
        items = []
        for entry in raw_lines or []:
            box, text, score = entry[0], str(entry[1]), float(entry[2])
            if score < min_score:
                continue
            xs = [float(p[0]) / upscale + x1 for p in box]
            ys = [float(p[1]) / upscale + y1 for p in box]
            items.append({"text": text, "score": score, "center": [sum(xs) / len(xs), sum(ys) / len(ys)]})
    else:
        res = ocr_tpl.ocr_roi(img, roi=roi, min_score=min_score)
        items = res.get("items") or []
    want = _normalize_label(target_text)
    if not want:
        return None
    # Prefer exact match, then substring / partial prefix match (e.g. "灰石遗迹" inside "灰石遗迹·简易节点")
    short_want = _normalize_label(target_text.split("·")[0])
    best: Optional[Tuple[int, float, float, str]] = None
    for item in items:  # type: ignore[union-attr]
        raw_txt = str(item.get("text", ""))
        norm = _normalize_label(raw_txt)
        if not norm:
            continue
        cx, cy = item["center"]  # type: ignore[index]
        rank = 0
        if norm == want:
            rank = 3
        elif want in norm or norm in want:
            rank = 2
        elif short_want and len(short_want) >= 2 and (short_want in norm or norm in short_want):
            rank = 1
        if rank > 0 and (best is None or rank > best[0]):
            best = (rank, float(cx), float(cy), raw_txt)
    if best is None:
        return None
    return (best[1], best[2], best[3])


def recover_local_map_anchor(
    locator: RouteAtlasLocator,
    *,
    map_id: Optional[str] = None,
    timeout: float = 12.0,
    abort_fn: Optional[Callable[[], bool]] = None,
) -> Dict[str, object]:
    """Open region map (M), register viewport + player marker via AZMF, then return to world HUD."""
    gw = focus_game()
    if abort_fn is not None and abort_fn():
        return {"ok": False, "aborted": True, "error": "aborted"}

    ctl.release_movement_keys()
    img0 = capture_client(gw=gw)
    opened_map = False
    if vision.check_hud_state(img0).get("in_world_hud"):
        ctl.tap("m", hold=0.06, after=0.85)
        opened_map = True

    t0 = time.time()
    anchor: Optional[Dict[str, object]] = None
    try:
        while time.time() - t0 < timeout:
            if abort_fn is not None and abort_fn():
                return {"ok": False, "aborted": True, "error": "aborted"}
            frame = capture_client(gw=gw)
            reg = locator.locate_local_map(frame, map_id=map_id, detect_player=True)
            if reg.get("ok") and reg.get("x") is not None and reg.get("y") is not None:
                anchor = {
                    "ok": True,
                    "method": "local_map_anchor",
                    "map_id": reg["map_id"],
                    "map_name": reg["map_name"],
                    "x": reg["x"],
                    "y": reg["y"],
                    "facing_deg": reg.get("facing_deg"),
                    "registration": reg.get("registration"),
                }
                break
            time.sleep(0.35)
    finally:
        if opened_map:
            for _ in range(2):
                if vision.check_hud_state(capture_client(gw=gw)).get("in_world_hud"):
                    break
                ctl.tap("esc", hold=0.06, after=0.55)

    if anchor is None:
        return {"ok": False, "error": "local_map_anchor_timeout"}
    return anchor


def teleport_to_node(
    locator: RouteAtlasLocator,
    map_id: str,
    teleport_id: str,
    *,
    timeout: float = 65.0,
    max_drags: int = 20,
    abort_fn: Optional[Callable[[], bool]] = None,
) -> Dict[str, object]:
    """Switch region if needed, pan region map to ``teleport_id``, confirm via OCR, and verify landing."""
    amap = locator.catalog.get_map(map_id)
    if amap is None:
        return {"ok": False, "error": f"unknown_map_id:{map_id}"}
    node = amap.get_teleport(teleport_id)
    if node is None:
        return {"ok": False, "error": f"unknown_teleport_id:{teleport_id}"}
    arrival_map = locator.catalog.get_map(node.arrival_map_id) or amap

    gw = focus_game()
    ctl.release_movement_keys()
    t0 = time.time()

    # 1. Ensure we are in open-world HUD (wait for loading / dismiss stray popups/revive/Esc menu) or already on a region map, then open M
    img = capture_client(gw=gw)
    hud0 = vision.check_hud_state(img)
    if hud0.get("loading"):
        world_ops.wait_for_hud(timeout=20.0, poll=0.45)
        img = capture_client(gw=gw)
        hud0 = vision.check_hud_state(img)
    if not hud0.get("in_world_hud"):
        if not locator.locate_local_map(img, detect_player=False).get("ok"):
            rec = ocr_tpl.recover_anomaly(auto_confirm_repair=False)
            if rec.get("executed") == "clicked_revive":
                world_ops.wait_for_hud(timeout=15.0, poll=0.45)
            img = capture_client(gw=gw)
        if not vision.check_hud_state(img).get("in_world_hud") and not locator.locate_local_map(img, detect_player=False).get("ok"):
            for _ in range(3):
                if vision.is_reward_popup(img):
                    ctl.mouse_click_client(960, 935, gw=gw)
                    time.sleep(0.55)
                else:
                    ctl.tap("esc", hold=0.06, after=0.55)
                img = capture_client(gw=gw)
                if vision.check_hud_state(img).get("in_world_hud"):
                    break
    if vision.check_hud_state(img).get("in_world_hud"):
        ctl.tap("m", hold=0.06, after=0.95)
        img = capture_client(gw=gw)

    # 2. Ensure target region map is displayed (retry M once if CloudShell swallowed the first tap)
    reg = locator.locate_local_map(img, map_id=map_id, detect_player=False)
    if not reg.get("ok") and vision.check_hud_state(img).get("in_world_hud"):
        ctl.tap("m", hold=0.08, after=1.15)
        img = capture_client(gw=gw)
        reg = locator.locate_local_map(img, map_id=map_id, detect_player=False)
    if not reg.get("ok"):
        # Check if currently on another region map -> click 世界地图 -> select target region
        world_ops._dismiss_map_drawer_if_open(gw)
        img = capture_client(gw=gw)
        wm_btn = _find_ocr_text_in_roi(img, "世界地图", (1660, 880, 1915, 1075))
        if wm_btn is not None:
            ctl.mouse_click_client(wm_btn[0], wm_btn[1], gw=gw)
        else:
            ctl.mouse_click_client(1810, 950, gw=gw)
        time.sleep(0.95)

        img_wm = capture_client(gw=gw)
        region_hit = _find_ocr_text_in_roi(img_wm, amap.name, (180, 120, 1740, 960))
        if region_hit is not None:
            ctl.mouse_click_client(region_hit[0], region_hit[1], gw=gw)
        elif map_id in WORLD_REGION_FALLBACKS:
            rx, ry = WORLD_REGION_FALLBACKS[map_id]
            ctl.mouse_click_client(rx, ry, gw=gw)
        else:
            return {"ok": False, "error": f"region_entry_not_found:{amap.name}"}
        time.sleep(1.0)
        img = capture_client(gw=gw)
        reg = locator.locate_local_map(img, map_id=map_id, detect_player=False)

    if not reg.get("ok"):
        if not vision.check_hud_state(capture_client(gw=gw)).get("in_world_hud"):
            ctl.tap("esc", hold=0.06, after=0.5)
        return {"ok": False, "error": f"target_region_registration_failed:{map_id}", "node": node.name}

    # 3. Pan viewport until target teleport icon projects inside the safe clickable area
    drags_done = 0
    for drag_idx in range(max_drags):
        if abort_fn is not None and abort_fn():
            return {"ok": False, "aborted": True, "error": "aborted"}
        tf: SimilarityTransform = reg["transform"]  # type: ignore[assignment]
        gesture = plan_map_drag(tf, node.x, node.y, origin_idx=drag_idx)
        if gesture is None:
            break
        (fx, fy), (tx, ty) = gesture
        ctl.mouse_drag_client(fx, fy, tx, ty, duration=0.35, steps=16, gw=gw)
        drags_done += 1
        time.sleep(0.45)
        img = capture_client(gw=gw)
        reg = locator.locate_local_map(img, map_id=map_id, detect_player=False)
        if not reg.get("ok"):
            time.sleep(0.35)
            img = capture_client(gw=gw)
            reg = locator.locate_local_map(img, map_id=map_id, detect_player=False)
            if not reg.get("ok"):
                return {"ok": False, "error": "lost_map_registration_during_pan", "drags": drags_done}

    tf = reg["transform"]  # type: ignore[assignment]
    if plan_map_drag(tf, node.x, node.y) is not None:
        return {"ok": False, "error": "teleport_node_still_offscreen", "drags": drags_done, "node": node.name}

    click_x, click_y = tf.unproject(node.x, node.y)
    # 4. Select node (handle overlap choices if multiple icons stack)
    ctl.mouse_click_client(click_x, click_y, gw=gw)
    time.sleep(0.75)
    img_sel = capture_client(gw=gw)

    # Check if right-hand teleport button is already visible; if not, check overlap list (map recenters on click)
    tp_btn = _find_ocr_text_in_roi(img_sel, "传送", (1500, 935, 1850, 1065), min_score=0.38)
    if tp_btn is None:
        ox1 = max(80, min(int(click_x) - 80, 960))
        oy1 = max(100, min(int(click_y) - 210, 280))
        ox2 = min(1840, max(int(click_x) + 420, 1650))
        oy2 = min(980, max(int(click_y) + 210, 860))
        overlap_hit = _find_ocr_text_in_roi(img_sel, node.name, (ox1, oy1, ox2, oy2), min_score=0.38, upscale=2)
        if overlap_hit is not None:
            ctl.mouse_click_client(overlap_hit[0], overlap_hit[1], gw=gw)
            time.sleep(0.65)
            img_sel = capture_client(gw=gw)
            tp_btn = _find_ocr_text_in_roi(img_sel, "传送", (1500, 935, 1850, 1065), min_score=0.38)

    # Verify node name on drawer header (2x upscaled for crisp 720p stylized map titles)
    drawer_match = _find_ocr_text_in_roi(img_sel, node.name, (1380, 30, 1915, 240), min_score=0.35, upscale=2)
    if tp_btn is None:
        # Retry small offsets around projected pin center (dismissing accidental '标记点' pin-creation drawer)
        for ox, oy in ((0.0, -12.0), (0.0, 10.0), (-10.0, 0.0), (10.0, 0.0)):
            if _find_ocr_text_in_roi(img_sel, "标记点", (1380, 30, 1750, 160), min_score=0.40) is not None:
                ctl.tap("esc", hold=0.06, after=0.45)
            ctl.mouse_click_client(
                max(100.0, min(1820.0, click_x + ox)),
                max(120.0, min(960.0, click_y + oy)),
                gw=gw,
            )
            time.sleep(0.70)
            img_sel = capture_client(gw=gw)
            tp_btn = _find_ocr_text_in_roi(img_sel, "传送", (1500, 935, 1850, 1065), min_score=0.38)
            if tp_btn is None:
                ox1 = max(80, min(int(click_x) - 80, 960))
                oy1 = max(100, min(int(click_y) - 210, 280))
                ox2 = min(1840, max(int(click_x) + 420, 1650))
                oy2 = min(980, max(int(click_y) + 210, 860))
                overlap_hit = _find_ocr_text_in_roi(img_sel, node.name, (ox1, oy1, ox2, oy2), min_score=0.38, upscale=2)
                if overlap_hit is not None:
                    ctl.mouse_click_client(overlap_hit[0], overlap_hit[1], gw=gw)
                    time.sleep(0.65)
                    img_sel = capture_client(gw=gw)
                    tp_btn = _find_ocr_text_in_roi(img_sel, "传送", (1500, 935, 1850, 1065), min_score=0.38)
            drawer_match = _find_ocr_text_in_roi(img_sel, node.name, (1380, 30, 1915, 240), min_score=0.35, upscale=2)
            if tp_btn is not None:
                break

    if tp_btn is not None:
        ctl.mouse_click_client(tp_btn[0], tp_btn[1], gw=gw)
    elif drawer_match is not None and _find_ocr_text_in_roi(img_sel, "标记点", (1380, 30, 1750, 160), min_score=0.40) is None:
        # Fallback to canonical teleport button only when node drawer is confirmed (never click '创建并追踪')
        ctl.mouse_click_client(1665, 995, gw=gw)
    else:
        for _ in range(2):
            if vision.check_hud_state(capture_client(gw=gw)).get("in_world_hud"):
                break
            ctl.tap("esc", hold=0.06, after=0.45)
        return {
            "ok": False,
            "error": "teleport_node_click_missed",
            "node": node.name,
            "drags": drags_done,
        }

    time.sleep(1.4)
    wait_res = world_ops.wait_for_hud(timeout=max(25.0, timeout - (time.time() - t0)), poll=0.6)
    if not wait_res.get("ok"):
        return {
            "ok": False,
            "error": "teleport_hud_timeout",
            "node": node.name,
            "drags": drags_done,
            "wait": wait_res,
        }

    # 5. Verify landing coordinates via AZTD around expected landing position
    landing_hint = (
        (node.landing_x, node.landing_y)
        if (node.landing_x is not None and node.landing_y is not None)
        else ((node.x, node.y) if node.arrival_map_id == map_id else None)
    )
    time.sleep(0.45)
    loc_land = locator.locate_minimap(
        capture_client(gw=gw),
        map_id=arrival_map.id,
        hint_xy=landing_hint,
        search_radius=240.0 if landing_hint is not None else 0.0,
        allow_sift=True,
    )
    landing_dist: Optional[float] = None
    if loc_land.get("ok") and landing_hint is not None:
        landing_dist = math.hypot(float(loc_land["x"]) - landing_hint[0], float(loc_land["y"]) - landing_hint[1])

    return {
        "ok": True,
        "map_id": arrival_map.id,
        "map_name": arrival_map.name,
        "teleport_id": teleport_id,
        "node_name": node.name,
        "drags": drags_done,
        "drawer_confirmed": drawer_match is not None,
        "drawer_text": drawer_match[2] if drawer_match is not None else None,
        "tp_button_confirmed": tp_btn is not None,
        "landing": loc_land,
        "landing_dist_px": round(landing_dist, 1) if landing_dist is not None else None,
        "elapsed_s": round(time.time() - t0, 2),
    }


def _dismiss_egg_showcase(
    gw,
    *,
    timeout: float = 6.5,
    abort_fn: Optional[Callable[[], bool]] = None,
) -> bool:
    """Wait for and dismiss the mystery-egg '获得' showcase overlay until open-world HUD returns."""
    t0 = time.time()
    saw_showcase = False
    world_since: Optional[float] = None
    clicks = 0
    while time.time() - t0 < timeout:
        if abort_fn is not None and abort_fn():
            break
        cur = capture_client(gw=gw)
        is_popup = vision.is_reward_popup(cur)
        if not is_popup and not vision.check_hud_state(cur).get("in_world_hud"):
            if _find_ocr_text_in_roi(cur, "点击界面任意处关闭", (740, 940, 1200, 1070), min_score=0.40) is not None:
                is_popup = True
            elif _find_ocr_text_in_roi(cur, "获得", (810, 210, 1120, 360), min_score=0.45) is not None:
                is_popup = True

        if is_popup:
            saw_showcase = True
            world_since = None
            if clicks < 4:
                ctl.mouse_click_client(960, 935, gw=gw)
                clicks += 1
                time.sleep(0.65)
                continue
        elif vision.check_hud_state(cur).get("in_world_hud"):
            now = time.time()
            if world_since is None:
                world_since = now
            # If we already dismissed the showcase, return promptly; otherwise wait 1.5s for fade-in
            if (saw_showcase and now - world_since >= 0.4) or (not saw_showcase and now - world_since >= 1.5):
                return saw_showcase
        time.sleep(0.25)
    return saw_showcase


def collect_at_waypoint(
    *,
    point_name: str = "",
    allowlist: Optional[Sequence[str]] = None,
    max_actions: int = 10,
    abort_fn: Optional[Callable[[], bool]] = None,
) -> Dict[str, object]:
    """Harvest/gather interactable items at the current waypoint using ``[F]`` OCR verification."""
    gw = focus_game()
    ctl.release_movement_keys()
    time.sleep(0.18)

    collected: List[Dict[str, object]] = []
    skipped: List[str] = []
    empty_streak = 0
    norm_point = _normalize_label(point_name)
    norm_allow = [_normalize_label(a) for a in allowlist if _normalize_label(a)] if allowlist else []

    for _ in range(max_actions):
        if abort_fn is not None and abort_fn():
            return {"ok": False, "aborted": True, "collected": collected, "skipped": skipped}

        img = capture_client(gw=gw)
        if vision.is_reward_popup(img):
            # Dismiss mystery egg / item obtained spotlight popup
            ctl.mouse_click_client(960, 935, gw=gw)
            time.sleep(0.50)
            continue

        prompt = ocr_tpl.read_interact_prompt(img)
        if not prompt.get("has_interact_f"):
            empty_streak += 1
            # Exit fast on transit points when there is clearly no [F] pill at all
            if empty_streak >= 2 or (not collected and float(prompt.get("ratio", 0.0)) < 0.15):
                break
            time.sleep(0.20)
            continue

        empty_streak = 0
        primary = str(prompt.get("primary") or "").strip()
        category = str(prompt.get("category") or "unknown")
        norm_primary = _normalize_label(primary)

        # Skip non-resource interactions unless route point explicitly targets it
        explicit_match = bool(norm_point and norm_primary and (norm_point in norm_primary or norm_primary in norm_point))
        if category in _SKIP_INTERACT_CATEGORIES and not explicit_match:
            skipped.append(f"{primary}:{category}")
            break

        if norm_allow and norm_primary:
            if not any(kw in norm_primary or norm_primary in kw for kw in norm_allow):
                skipped.append(f"{primary}:filtered")
                break

        ctl.tap("f", hold=0.05, after=0.35)
        is_egg = ("蛋" in primary) or ("蛋" in point_name)
        is_tool = (not is_egg) and (
            any(kw in primary for kw in _TOOL_KEYWORDS) or any(kw in point_name for kw in _TOOL_KEYWORDS)
        )
        entry_rec: Dict[str, object] = {
            "label": primary or point_name or "item",
            "category": category,
            "tool": is_tool,
            "egg": is_egg,
        }

        if is_egg:
            entry_rec["showcase_dismissed"] = _dismiss_egg_showcase(gw, abort_fn=abort_fn)
        elif "前往" in primary:
            # Village/region exit portal triggers a loading transition
            time.sleep(1.0)
            entry_rec["portal_wait"] = world_ops.wait_for_hud(timeout=20.0, poll=0.5)
        elif is_tool:
            # Wait for mining/logging animation to finish and [F] list to settle
            t_wait = time.time()
            time.sleep(0.8)
            while time.time() - t_wait < 5.5:
                if abort_fn is not None and abort_fn():
                    break
                cur = capture_client(gw=gw)
                if vision.is_reward_popup(cur):
                    ctl.mouse_click_client(960, 935, gw=gw)
                    time.sleep(0.45)
                    continue
                if vision.detect_interact_prompt(cur)[0]:
                    # Prompt returned after tool swing (more drops or next node)
                    break
                if time.time() - t_wait >= 2.2:
                    break
                time.sleep(0.30)
        else:
            # Brief check for unexpected reward popup after pickup
            time.sleep(0.25)
            post = capture_client(gw=gw)
            if vision.is_reward_popup(post):
                ctl.mouse_click_client(960, 935, gw=gw)
                time.sleep(0.45)
        collected.append(entry_rec)

    return {
        "ok": True,
        "count": len(collected),
        "collected": collected,
        "skipped": skipped,
    }


def _double_jump_move(
    direction: str = "w",
    duration: float = 0.65,
    abort_fn: Optional[Callable[[], bool]] = None,
) -> bool:
    """Hold movement keys while performing a double-jump (二段跳) to clear ledges/platforms/stilts."""
    keys = [ch for ch in direction.lower() if ch in ("w", "a", "s", "d")] or ["w"]
    completed = True
    try:
        for k in keys:
            ctl.key_down(k)
        time.sleep(0.08)
        ctl.tap("space", hold=0.06, after=0.22)
        if abort_fn is not None and abort_fn():
            return False
        ctl.tap("space", hold=0.06, after=0.0)
        rem = max(0.10, duration - 0.36)
        t_end = time.time() + rem
        while time.time() < t_end:
            if abort_fn is not None and abort_fn():
                completed = False
                break
            time.sleep(0.03)
    finally:
        for k in reversed(keys):
            ctl.key_up(k)
    return completed


def move_to_coordinate(
    locator: RouteAtlasLocator,
    map_id: str,
    target_x: float,
    target_y: float,
    *,
    arrive_px: Optional[float] = None,
    timeout: float = 90.0,
    max_steps: int = 65,
    sprint_above: float = 28.0,
    allow_sift: bool = True,
    initial_hint_xy: Optional[Tuple[float, float]] = None,
    is_transit: bool = False,
    abort_fn: Optional[Callable[[], bool]] = None,
) -> Dict[str, object]:
    """Closed-loop coordinate travel in atlas pixel space using AZTD localization + bitmap-IoU heading."""
    amap: Optional[AtlasMap] = locator.catalog.get_map(map_id)
    if amap is None:
        return {"ok": False, "error": f"unknown_map_id:{map_id}"}

    is_cloud = backend.is_cloud_active()
    tol = float(arrive_px) if arrive_px is not None else (6.0 if is_cloud else 4.5)
    mscale = max(0.5, float(amap.movement_scale))
    gw = focus_game()
    t0 = time.time()

    px_per_deg = 6.0 if is_cloud else 6.2
    last_xy: Optional[Tuple[float, float]] = initial_hint_xy
    prev_xy: Optional[Tuple[float, float]] = None
    last_action_was_move = False
    last_move_dur = 0.0
    lost_streak = 0
    stuck_streak = 0
    no_progress_streak = 0
    best_dist = float("inf")
    no_heading_streak = 0
    side_idx = 0
    steps_taken = 0
    track: List[List[float]] = []

    try:
        for step in range(max_steps):
            if abort_fn is not None and abort_fn():
                return {"ok": False, "aborted": True, "error": "aborted", "steps": steps_taken, "track": track}
            if time.time() - t0 > timeout:
                return {"ok": False, "error": "move_timeout", "steps": steps_taken, "track": track}

            frame = capture_client(gw=gw)
            hud = vision.check_hud_state(frame)
            if not hud.get("in_world_hud"):
                if vision.is_reward_popup(frame):
                    ctl.mouse_click_client(960, 935, gw=gw)
                    time.sleep(0.40)
                    continue
                if hud.get("loading"):
                    if world_ops.wait_for_hud(timeout=20.0, poll=0.45).get("ok"):
                        continue
                # Tolerate brief hit-flash / low-HP / stream-glitch HUD flickers before aborting
                recovered_hud = False
                for _ in range(4):
                    time.sleep(0.45)
                    if abort_fn is not None and abort_fn():
                        return {"ok": False, "aborted": True, "error": "aborted", "steps": steps_taken, "track": track}
                    frame = capture_client(gw=gw)
                    hud = vision.check_hud_state(frame)
                    if hud.get("in_world_hud"):
                        recovered_hud = True
                        break
                    if vision.is_reward_popup(frame):
                        ctl.mouse_click_client(960, 935, gw=gw)
                        time.sleep(0.45)
                        if vision.check_hud_state(capture_client(gw=gw)).get("in_world_hud"):
                            recovered_hud = True
                            break
                if not recovered_hud:
                    rec = ocr_tpl.recover_anomaly(auto_confirm_repair=False)
                    if rec.get("executed") == "clicked_revive":
                        world_ops.wait_for_hud(timeout=15.0, poll=0.45)
                        last_xy = None
                        prev_xy = None
                    if vision.check_hud_state(capture_client(gw=gw)).get("in_world_hud"):
                        recovered_hud = True
                if recovered_hud:
                    continue
                return {"ok": False, "error": "not_in_world_hud", "steps": steps_taken, "track": track}

            # Use fast local search around last_xy (including step 0 if seeded), forcing a global check every 6 steps
            use_hint = last_xy if (last_xy is not None and (step == 0 or step % 6 != 0)) else None
            loc = locator.locate_minimap(
                frame,
                map_id=map_id,
                hint_xy=use_hint,
                search_radius=180.0 * mscale if use_hint is not None else 0.0,
                allow_sift=False,
            )
            # Reject spurious single-step global jumps (> 180*mscale px) when local tracking still locks
            if (
                use_hint is None
                and last_xy is not None
                and loc.get("ok")
                and math.hypot(float(loc["x"]) - last_xy[0], float(loc["y"]) - last_xy[1]) > 180.0 * mscale
            ):
                loc_local = locator.locate_minimap(
                    frame,
                    map_id=map_id,
                    hint_xy=last_xy,
                    search_radius=180.0 * mscale,
                    allow_sift=False,
                )
                if loc_local.get("ok"):
                    loc = loc_local
            if not loc.get("ok") and use_hint is not None:
                loc = locator.locate_minimap(frame, map_id=map_id, allow_sift=allow_sift)
            elif not loc.get("ok") and last_xy is not None and use_hint is None:
                # Global check failed on sparse terrain; fall back to continuity-constrained local search
                loc = locator.locate_minimap(
                    frame,
                    map_id=map_id,
                    hint_xy=last_xy,
                    search_radius=180.0 * mscale,
                    allow_sift=allow_sift,
                )
            elif not loc.get("ok") and allow_sift:
                loc = locator.locate_minimap(frame, map_id=map_id, allow_sift=True)

            if not loc.get("ok"):
                lost_streak += 1
                if lost_streak >= 3:
                    anchor = recover_local_map_anchor(locator, map_id=map_id, abort_fn=abort_fn)
                    if anchor.get("ok"):
                        loc = anchor
                        lost_streak = 0
                    else:
                        return {
                            "ok": False,
                            "error": "localization_lost",
                            "steps": steps_taken,
                            "track": track,
                        }
                else:
                    time.sleep(0.20)
                    continue
            else:
                lost_streak = 0

            cx, cy = float(loc["x"]), float(loc["y"])
            facing = loc.get("facing_deg")
            cur_xy = (cx, cy)
            track.append([round(cx, 1), round(cy, 1)])
            dist = math.hypot(target_x - cx, target_y - cy)

            if dist <= tol:
                return {
                    "ok": True,
                    "arrived": True,
                    "map_id": map_id,
                    "x": round(cx, 2),
                    "y": round(cy, 2),
                    "dist_px": round(dist, 2),
                    "steps": steps_taken,
                    "elapsed_s": round(time.time() - t0, 2),
                    "track": track,
                }

            # Track best distance across ALL steps (moves + turns) to catch wall-sliding and turn-in-place loops
            if dist < best_dist - 1.5:
                best_dist = dist
                no_progress_streak = 0
                stuck_streak = 0
            else:
                no_progress_streak += 1

            # Trigger obstacle avoidance on stalled movement OR sustained lack of progress toward target
            moved_stall = (
                last_xy is not None
                and last_action_was_move
                and math.hypot(cx - last_xy[0], cy - last_xy[1]) < (1.2 if last_move_dur < 0.22 else 2.2)
            )
            progress_stall = no_progress_streak >= 6 and dist > tol * 2.0
            if moved_stall or progress_stall:
                stuck_streak += 1
                no_progress_streak = 0
                if is_transit and dist <= 32.0 and stuck_streak >= 4:
                    return {
                        "ok": True,
                        "arrived": True,
                        "transit_bypass": True,
                        "map_id": map_id,
                        "x": round(cx, 2),
                        "y": round(cy, 2),
                        "dist_px": round(dist, 2),
                        "steps": steps_taken,
                        "elapsed_s": round(time.time() - t0, 2),
                        "track": track,
                    }
                if stuck_streak >= 8:
                    return {
                        "ok": False,
                        "error": "stuck_unable_to_advance",
                        "x": round(cx, 2),
                        "y": round(cy, 2),
                        "dist_px": round(dist, 2),
                        "steps": steps_taken,
                        "track": track,
                    }
                if stuck_streak == 1:
                    # First attempt: straight double-jump to climb over low ledges / tent decks
                    _double_jump_move("w", duration=0.55, abort_fn=abort_fn)
                elif stuck_streak in (3, 5) and map_id != "200000" and dist >= 18.0:
                    # Back out of rock crevices/overhangs briefly before escalating to 3D flying-mount cliff hop
                    from . import flight

                    ctl.hold_keys(["s"], 0.65)
                    time.sleep(0.15)
                    hop_bearing = atlas_bearing(cur_xy, (target_x, target_y))
                    hop_sec = max(1.2, min(3.0, dist / (60.0 * mscale)))
                    flight.fly_to_bearing(
                        hop_bearing,
                        fly_sec=hop_sec,
                        climb_sec=2.6,
                        boost=True,
                        land=True,
                        abort_fn=abort_fn,
                    )
                else:
                    # Pure lateral sidestep + double-jump (no 'w' pushing into tent poles/trees)
                    side = "d" if (side_idx % 2 == 0) else "a"
                    side_idx += 1
                    _double_jump_move(side, duration=0.85 if stuck_streak <= 3 else 1.10, abort_fn=abort_fn)
                time.sleep(0.25)
                last_xy = cur_xy
                last_action_was_move = True
                last_move_dur = 0.55
                steps_taken += 1
                continue
            prev_xy = last_xy
            last_xy = cur_xy

            # Ensure we have a valid heading before steering (fall back to displacement bearing if occluded)
            if facing is None and prev_xy is not None and math.hypot(cx - prev_xy[0], cy - prev_xy[1]) >= 2.5:
                facing = atlas_bearing(prev_xy, cur_xy)
            if facing is None:
                no_heading_streak += 1
                if no_heading_streak >= 3:
                    # Arrow is occluded and we cannot move forward; jump/sidestep out of occlusion
                    side = "d" if (side_idx % 2 == 0) else "a"
                    side_idx += 1
                    _double_jump_move(f"w{side}", duration=0.55, abort_fn=abort_fn)
                    time.sleep(0.20)
                    last_action_was_move = True
                    last_move_dur = 0.55
                    no_heading_streak = 0
                else:
                    ctl.hold_keys(["w"], 0.18)
                    time.sleep(0.14)
                    last_action_was_move = True
                    last_move_dur = 0.18
                steps_taken += 1
                continue
            no_heading_streak = 0

            bearing = atlas_bearing(cur_xy, (target_x, target_y))
            delta = shortest_angle_delta(bearing, float(facing))
            yaw_tol = 14.0 if dist > 45.0 else (11.0 if dist > 14.0 else 9.0)

            if abs(delta) > yaw_tol:
                raw_dx = int(round(delta * px_per_deg))
                step_dx = max(-720, min(720, raw_dx))
                if abs(step_dx) >= 18:
                    actions.turn_camera(step_dx, 0, steps=max(6, abs(step_dx) // 35), step_delay=0.010)
                    time.sleep(0.12 if is_cloud else 0.08)
                    # Brief forward tap aligns the character arrow with the turned camera
                    ctl.hold_keys(["w"], 0.18 if dist > 16.0 else 0.10)
                    time.sleep(0.14 if is_cloud else 0.08)
                    after_img = capture_client(gw=gw)
                    after_loc = locator.locate_minimap(
                        after_img, map_id=map_id, hint_xy=cur_xy, search_radius=65.0 * mscale
                    )
                    new_facing = after_loc.get("facing_deg")
                    if new_facing is not None:
                        actual_change = shortest_angle_delta(float(new_facing), float(facing))
                        if abs(actual_change) >= 8.0 and (actual_change * step_dx) > 0:
                            measured = step_dx / actual_change
                            if 2.5 <= measured <= 14.0:
                                px_per_deg = 0.45 * px_per_deg + 0.55 * measured
                    last_action_was_move = False
                    steps_taken += 1
                    continue

            # Distance-adaptive movement burst
            if dist > sprint_above:
                use_sprint = True
                dur = max(0.32, min(1.55, dist / (86.0 * mscale)))
            elif dist > 12.0:
                use_sprint = False
                dur = max(0.18, min(0.65, dist / (55.0 * mscale)))
            else:
                use_sprint = False
                dur = max(0.08, min(0.22, dist / (42.0 * mscale)))

            completed = actions.walk("w", duration=dur, sprint=use_sprint, jump=False, spam_f=False, abort_fn=abort_fn)
            last_action_was_move = True
            last_move_dur = dur
            steps_taken += 1
            if not completed:
                return {"ok": False, "aborted": True, "error": "aborted", "steps": steps_taken, "track": track}
            time.sleep(0.09 if is_cloud else 0.06)

        return {
            "ok": False,
            "error": "max_steps_exceeded",
            "steps": steps_taken,
            "track": track,
        }
    finally:
        ctl.release_movement_keys()


# Village-exit portal path inside 夏露露村 (200000) that lands at 新芽山谷 (100000) ~(3704.6, 7695.7)
_VILLAGE_EXIT_LANDING_XY: Tuple[float, float] = (3704.6, 7695.7)
_VILLAGE_EXIT_WAYPOINTS: Tuple[Tuple[float, float], ...] = (
    (1089.4, 802.6),
    (1085.3, 913.9),
    (1082.9, 1076.6),
    (1109.8, 1210.3),
    (1100.71, 1422.83),
)


def _log_progress(msg: str) -> None:
    try:
        sys.stderr.write(msg + "\n")
        sys.stderr.flush()
    except Exception:
        pass


def _bootstrap_route_start(
    locator: RouteAtlasLocator,
    pt_map_id: str,
    target_x: float,
    target_y: float,
    *,
    abort_fn: Optional[Callable[[], bool]] = None,
) -> Optional[Dict[str, object]]:
    """Bring the player near a route's first non-teleport waypoint if starting on another map or far away.

    Handles the common AzurAssistant pattern where a 新芽山谷 (100000) route begins at
    ``出村后的传送点位`` (~3704.6, 7695.7) without an explicit teleport step by exiting
    夏露露村 (200000) via the south gate portal. Otherwise teleports to the nearest
    same-map Star Vein when it is closer than the current position.
    """
    amap = locator.catalog.get_map(pt_map_id)
    if amap is None:
        return None
    mscale = max(0.5, float(amap.movement_scale))
    gw = focus_game()
    frame = capture_client(gw=gw)
    cur = locator.locate_minimap(frame, allow_sift=False)
    cur_map = str(cur.get("map_id") or "") if cur.get("ok") else ""
    cur_dist = (
        math.hypot(float(cur["x"]) - target_x, float(cur["y"]) - target_y)
        if cur.get("ok") and cur_map == pt_map_id and cur.get("x") is not None and cur.get("y") is not None
        else float("inf")
    )
    if cur_map == pt_map_id and cur_dist <= 350.0 * mscale:
        return None

    # Special case: 新芽山谷 village-exit landing (出村后的传送点位)
    if (
        pt_map_id == "100000"
        and math.hypot(target_x - _VILLAGE_EXIT_LANDING_XY[0], target_y - _VILLAGE_EXIT_LANDING_XY[1]) <= 350.0
        and locator.catalog.get_map("200000") is not None
    ):
        _log_progress("[route] bootstrap: exiting 夏露露村 (200000) to reach 出村后的传送点位")
        if cur_map != "200000":
            tp_res = teleport_to_node(locator, "200000", "village-star-node", abort_fn=abort_fn)
            if not tp_res.get("ok"):
                return {"ok": False, "action": "bootstrap_village_exit", "error": tp_res.get("error")}
        hint_xy: Optional[Tuple[float, float]] = None
        for wx, wy in _VILLAGE_EXIT_WAYPOINTS:
            mv = move_to_coordinate(
                locator,
                "200000",
                wx,
                wy,
                arrive_px=12.0 if (wx, wy) != _VILLAGE_EXIT_WAYPOINTS[-1] else 7.0,
                initial_hint_xy=hint_xy,
                is_transit=(wx, wy) != _VILLAGE_EXIT_WAYPOINTS[-1],
                abort_fn=abort_fn,
            )
            if mv.get("x") is not None and mv.get("y") is not None:
                hint_xy = (float(mv["x"]), float(mv["y"]))
            # Check if walking onto the portal auto-transitioned or triggered [F] 前往
            if not mv.get("ok") and mv.get("error") == "not_in_world_hud":
                world_ops.wait_for_hud(timeout=20.0, poll=0.5)
                break
        # Interact with exit portal [F] 前往新芽山谷 if still in 200000
        post_frame = capture_client(gw=gw)
        post_loc = locator.locate_minimap(post_frame, allow_sift=False)
        if not (post_loc.get("ok") and str(post_loc.get("map_id")) == "100000"):
            collect_at_waypoint(point_name="前往新芽山谷", allowlist=["前往", "新芽山谷"], max_actions=3, abort_fn=abort_fn)
            world_ops.wait_for_hud(timeout=20.0, poll=0.5)
        land = locator.locate_minimap(capture_client(gw=gw), map_id="100000", allow_sift=False)
        return {"ok": bool(land.get("ok")), "action": "bootstrap_village_exit", "landing": land}

    # General fallback: nearest same-map Star Vein
    candidates = [t for t in amap.teleports if t.arrival_map_id == pt_map_id]
    if not candidates:
        return None
    nearest = min(candidates, key=lambda t: math.hypot(t.x - target_x, t.y - target_y))
    tp_dist = math.hypot(nearest.x - target_x, nearest.y - target_y)
    if cur_map != pt_map_id or tp_dist + 120.0 * mscale < cur_dist:
        _log_progress(f"[route] bootstrap: teleporting to nearest node {nearest.id} ({nearest.name}) dist={tp_dist:.0f}px")
        tp_res = teleport_to_node(locator, pt_map_id, nearest.id, abort_fn=abort_fn)
        return {"ok": bool(tp_res.get("ok")), "action": "bootstrap_nearest_teleport", "teleport_id": nearest.id, "result": tp_res}
    return None


def run_route(
    route_path: str,
    *,
    assets_dir: Optional[str] = None,
    pickup: Optional[bool] = None,
    allowlist: Optional[Sequence[str]] = None,
    start_index: int = 0,
    end_index: Optional[int] = None,
    no_teleport: bool = False,
    arrive_px: Optional[float] = None,
    dry_run: bool = False,
    idle_sec: float = 0.0,
    skip_stuck_waypoints: bool = False,
    abort_fn: Optional[Callable[[], bool]] = None,
) -> Dict[str, object]:
    """Validate and execute an AzurAssistant route JSON file step by step."""
    catalog = load_atlas_catalog(assets_dir, available_only=True)
    route: RouteDefinition = load_route_file(route_path, catalog, validate=True)
    do_pickup = bool(route.auto_pickup) if pickup is None else bool(pickup)

    total = len(route.points)
    s_idx = max(0, int(start_index))
    e_idx = total if end_index is None else min(total, int(end_index))
    if s_idx >= e_idx:
        return {"ok": False, "error": f"invalid_index_range:{s_idx}..{e_idx}", "summary": route.to_summary()}

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "auto_pickup": do_pickup,
            "range": [s_idx, e_idx],
            "summary": route.to_summary(),
            "points": [
                {
                    "index": i,
                    "name": route.points[i].name,
                    "kind": "teleport" if route.points[i].is_teleport else "waypoint",
                    "map_id": (route.points[i].map or route.map).id,
                    "teleport_id": route.points[i].teleport_id,
                    "x": route.points[i].x,
                    "y": route.points[i].y,
                }
                for i in range(s_idx, e_idx)
            ],
        }

    # Optional cooperative human-input yield
    monitor = None
    eff_abort = abort_fn
    if idle_sec > 0.0 and not backend.is_cloud_active():
        from . import coop

        monitor = coop.PhysicalInputMonitor()
        monitor.start()
        monitor.wait_until_idle(idle_sec)

        def _coop_abort() -> bool:
            if abort_fn is not None and abort_fn():
                return True
            return monitor.user_active(grace_sec=0.15)

        eff_abort = _coop_abort

    locator = RouteAtlasLocator(catalog)
    t0 = time.time()
    step_logs: List[Dict[str, object]] = []
    ok = True
    error: Optional[str] = None
    last_known_map: Optional[str] = None
    last_known_xy: Optional[Tuple[float, float]] = None
    consecutive_stuck = 0
    skipped_waypoints = 0
    skip_until_teleport = False

    try:
        _log_progress(f"[route] START {route.name} ({e_idx - s_idx} pts, pickup={do_pickup})")
        for idx in range(s_idx, e_idx):
            if eff_abort is not None and eff_abort():
                ok = False
                error = "aborted"
                break
            pt = route.points[idx]
            pt_map_id = (pt.map or route.map).id
            if idx == s_idx and not pt.is_teleport and not no_teleport:
                boot = _bootstrap_route_start(
                    locator,
                    pt_map_id,
                    float(pt.x),  # type: ignore[arg-type]
                    float(pt.y),  # type: ignore[arg-type]
                    abort_fn=eff_abort,
                )
                if boot is not None:
                    land = boot.get("landing") or (
                        boot.get("result", {}).get("landing") if isinstance(boot.get("result"), dict) else None
                    )
                    if isinstance(land, dict) and land.get("ok") and land.get("x") is not None and land.get("y") is not None:
                        last_known_map = str(land.get("map_id") or pt_map_id)
                        last_known_xy = (float(land["x"]), float(land["y"]))
            if skip_until_teleport and not pt.is_teleport:
                skipped_waypoints += 1
                step_logs.append({"index": idx, "name": pt.name, "map_id": pt_map_id, "kind": "waypoint", "skipped_until_teleport": True})
                continue
            if pt.is_teleport:
                skip_until_teleport = False
                consecutive_stuck = 0
            entry: Dict[str, object] = {
                "index": idx,
                "name": pt.name,
                "map_id": pt_map_id,
                "kind": "teleport" if pt.is_teleport else "waypoint",
            }
            if pt.is_teleport:
                if no_teleport:
                    entry["skipped"] = True
                    step_logs.append(entry)
                    continue
                tp_res = teleport_to_node(locator, pt_map_id, str(pt.teleport_id), abort_fn=eff_abort)
                _log_progress(f"[route] {route.name} [{idx+1}/{e_idx}] TP {pt.teleport_id} ok={tp_res.get('ok')} err={tp_res.get('error')}")
                entry["result"] = tp_res
                step_logs.append(entry)
                if not tp_res.get("ok"):
                    ok = False
                    error = str(tp_res.get("error") or "teleport_failed")
                    break
                land = tp_res.get("landing")
                if isinstance(land, dict) and land.get("ok") and land.get("x") is not None and land.get("y") is not None:
                    last_known_map = str(land.get("map_id") or tp_res.get("map_id") or pt_map_id)
                    last_known_xy = (float(land["x"]), float(land["y"]))
                else:
                    last_known_map = None
                    last_known_xy = None
            else:
                # Tighter arrival tolerance on non-transit harvest/egg waypoints (and final point) so [F] is reliably in range
                is_transit = pt.name in ("途径点", "路径点") and idx < (e_idx - 1)
                eff_arrive = arrive_px
                if eff_arrive is None:
                    eff_arrive = (6.0 if backend.is_cloud_active() else 4.5) if is_transit else 4.5
                init_hint = last_known_xy if last_known_map == pt_map_id else None
                mv_res = move_to_coordinate(
                    locator,
                    pt_map_id,
                    float(pt.x),  # type: ignore[arg-type]
                    float(pt.y),  # type: ignore[arg-type]
                    arrive_px=eff_arrive,
                    initial_hint_xy=init_hint,
                    is_transit=is_transit,
                    abort_fn=eff_abort,
                )
                entry["move"] = mv_res
                if not mv_res.get("ok"):
                    mv_err = mv_res.get("error")
                    if is_transit and mv_err in ("stuck_unable_to_advance", "max_steps_exceeded", "move_timeout"):
                        _log_progress(f"[route] {route.name} [{idx+1}/{e_idx}] WP {pt.name} transit_skipped err={mv_err}")
                        entry["transit_skipped"] = True
                        if mv_res.get("x") is not None and mv_res.get("y") is not None:
                            last_known_map = pt_map_id
                            last_known_xy = (float(mv_res["x"]), float(mv_res["y"]))
                        step_logs.append(entry)
                        continue
                    if skip_stuck_waypoints and mv_err in (
                        "stuck_unable_to_advance",
                        "max_steps_exceeded",
                        "move_timeout",
                        "localization_lost",
                        "not_in_world_hud",
                    ):
                        _log_progress(f"[route] {route.name} [{idx+1}/{e_idx}] WP {pt.name} skipped_stuck err={mv_err}")
                        entry["skipped_stuck"] = True
                        skipped_waypoints += 1
                        consecutive_stuck += 1
                        if mv_res.get("x") is not None and mv_res.get("y") is not None:
                            last_known_map = pt_map_id
                            last_known_xy = (float(mv_res["x"]), float(mv_res["y"]))
                        if consecutive_stuck >= 2 or mv_err == "not_in_world_hud":
                            skip_until_teleport = True
                        step_logs.append(entry)
                        continue
                    step_logs.append(entry)
                    ok = False
                    error = str(mv_err or "move_failed")
                    break
                consecutive_stuck = 0
                if mv_res.get("x") is not None and mv_res.get("y") is not None:
                    last_known_map = pt_map_id
                    last_known_xy = (float(mv_res["x"]), float(mv_res["y"]))
                if do_pickup:
                    pk_res = collect_at_waypoint(
                        point_name=pt.name,
                        allowlist=allowlist,
                        abort_fn=eff_abort,
                    )
                    entry["pickup"] = pk_res
                    if pk_res.get("aborted"):
                        step_logs.append(entry)
                        ok = False
                        error = "aborted"
                        break
                _log_progress(
                    f"[route] {route.name} [{idx+1}/{e_idx}] WP {pt.name} ok=True dist={mv_res.get('dist_px')} "
                    f"steps={mv_res.get('steps')} picked={entry.get('pickup', {}).get('count', 0)}"
                )
                step_logs.append(entry)
    finally:
        ctl.release_movement_keys()
        if monitor is not None:
            monitor.stop()

    return {
        "ok": ok,
        "error": error,
        "route_name": route.name,
        "auto_pickup": do_pickup,
        "completed_points": len(step_logs),
        "planned_points": e_idx - s_idx,
        "skipped_waypoints": skipped_waypoints,
        "elapsed_s": round(time.time() - t0, 2),
        "steps": step_logs,
    }


__all__ = [
    "WORLD_REGION_FALLBACKS",
    "atlas_bearing",
    "collect_at_waypoint",
    "move_to_coordinate",
    "plan_map_drag",
    "recover_local_map_anchor",
    "run_route",
    "shortest_angle_delta",
    "teleport_to_node",
]
