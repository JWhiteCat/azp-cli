"""Quest perception, Journal (`J`) navigation, smart dialog/handover, and closed-loop quest following.

Offline helpers (``read_hud_quest_tracker``, ``has_dialog_skip_button``, ``is_handover_panel``,
``detect_quest_marker_3d``) work purely on PIL/NumPy images with zero Win32 I/O imports.
"""

from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional, Tuple

from . import actions, coords, input_ctl as ctl, minimap, nav, vision
from .win import capture_client, focus_game as ensure_focus
from .ocr_engine import _to_rgb_1080, is_ocr_available, ocr_roi
from .screen_semantics import detect_floating_markers, read_interact_prompt

# Calibrated 1920x1080 Quest Journal (J) ROIs
QUEST_HUD_ROI = (20, 240, 440, 460)
QUEST_LIST_ROI = (210, 110, 560, 910)
QUEST_DETAIL_ROI = (720, 130, 1650, 420)
QUEST_BTN_ROI = (1250, 780, 1660, 870)
QUEST_BOTTOM_TABS_ROI = (560, 945, 1360, 1025)
DIALOG_AUTO_ROI = (1640, 25, 1750, 66)
DIALOG_SKIP_ROI = (1760, 25, 1895, 66)
DIALOG_OPTIONS_ROI = (1180, 380, 1820, 780)
DIALOG_CHOICE_PILL_ROI = (1390, 520, 1820, 760)


def read_hud_quest_tracker(img) -> Dict[str, object]:
    """OCR the left-hand HUD quest tracker (active main + tracked side quest)."""
    if not is_ocr_available():
        return {"lines": [], "side_title": "", "side_objective": "", "region_hint": ""}
    res = ocr_roi(img, roi=QUEST_HUD_ROI, min_score=0.45, anchor="tl")
    items = res["items"]
    lines = [str(it["text"]).strip() for it in items if str(it["text"]).strip()]

    # Filter out top main-story placeholder lines ("敬请期待", "紧锣密鼓准备中")
    side_lines: List[str] = []
    region_hint = ""
    for ln in lines:
        clean = ln.lstrip("#◆●•·* ")
        if any(k in clean for k in ("敬请期待", "紧锣密鼓", "密鼓", "准备中")):
            continue
        if clean.startswith("前往") or ("前往" in clean and len(clean) <= 14):
            region_hint = clean
            continue
        side_lines.append(clean)

    side_title = side_lines[0] if len(side_lines) >= 1 else ""
    side_objective = side_lines[1] if len(side_lines) >= 2 else ""
    return {
        "lines": lines,
        "side_title": side_title,
        "side_objective": side_objective,
        "region_hint": region_hint,
        "ocr_ms": res["elapsed_ms"],
    }


def has_dialog_skip_button(img, use_ocr: bool = False) -> bool:
    """Detect the top-right dark ``>> SKIP`` pill shown during quest dialogue/cutscenes."""
    hud = vision.check_hud_state(img)
    if hud["in_world_hud"] or hud["loading"]:
        return False
    arr = _to_rgb_1080(img)
    x1, y1, x2, y2 = DIALOG_SKIP_ROI
    patch = arr[y1:y2, x1:x2]
    dark75 = float(((patch[:, :, 0] < 75) & (patch[:, :, 1] < 75) & (patch[:, :, 2] < 75)).mean())
    dark135 = float(((patch[:, :, 0] < 135) & (patch[:, :, 1] < 135) & (patch[:, :, 2] < 135)).mean())
    ax1, ay1, ax2, ay2 = DIALOG_AUTO_ROI
    apatch = arr[ay1:ay2, ax1:ax2]
    auto135 = float(((apatch[:, :, 0] < 135) & (apatch[:, :, 1] < 135) & (apatch[:, :, 2] < 135)).mean())
    # Cutscenes sometimes show only dark >> SKIP; dialogue over bright foliage shows both translucent AUTO & SKIP
    if not (dark75 >= 0.55 or (dark135 >= 0.65 and auto135 >= 0.65)):
        return False
    if use_ocr and is_ocr_available():
        res = ocr_roi(img, roi=(1700, 15, 1915, 85), min_score=0.40, anchor="tr")
        texts = " ".join(str(it["text"]).upper() for it in res["items"])
        return "SKIP" in texts or "跳过" in texts
    return True


def has_dialog_choices(img) -> bool:
    """Detect right-hand white translucent dialogue branch pills (selectable via [F])."""
    hud = vision.check_hud_state(img)
    if hud["in_world_hud"] or hud["loading"]:
        return False
    arr = _to_rgb_1080(img)
    x1, y1, x2, y2 = DIALOG_CHOICE_PILL_ROI
    patch = arr[y1:y2, x1:x2]
    bright = float(((patch[:, :, 0] > 195) & (patch[:, :, 1] > 195) & (patch[:, :, 2] > 195)).mean())
    return 0.10 <= bright <= 0.65


def is_handover_panel(img) -> bool:
    """Detect the right-hand white translucent item handover panel (``提交`` button at 1598, 915)."""
    hud = vision.check_hud_state(img)
    if hud["in_world_hud"] or hud["loading"]:
        return False
    arr = _to_rgb_1080(img)
    btn = arr[880:950, 1370:1825]
    bg = arr[300:700, 1300:1850]
    btn_dark = float(((btn[:, :, 0] < 75) & (btn[:, :, 1] < 75) & (btn[:, :, 2] < 75)).mean())
    bg_light = float(((bg[:, :, 0] > 185) & (bg[:, :, 1] > 185) & (bg[:, :, 2] > 185)).mean())
    return btn_dark > 0.45 and bg_light > 0.78


def detect_quest_marker_3d(
    img,
    *,
    use_ocr: bool = True,
    threshold: float = 0.76,
) -> Optional[Dict[str, object]]:
    """Detect the tracked 3D floating blue lotus quest marker (with optional meter distance)."""
    markers = detect_floating_markers(img, kinds=("quest",), use_ocr=use_ocr, threshold=threshold)
    if not markers:
        return None
    markers.sort(key=lambda m: float(m.get("score", 0.0)), reverse=True)
    return markers[0]


def quest_status(img=None, *, use_ocr: bool = True) -> Dict[str, object]:
    """Inspect active quest HUD, minimap blue lotus marker, 3D floating marker, and [F] prompt."""
    if img is None:
        gw = ensure_focus()
        img = capture_client(gw=gw)
    hud = vision.check_hud_state(img)
    tracker = read_hud_quest_tracker(img) if (use_ocr and hud["in_world_hud"]) else {}
    mm_quest = minimap.detect_minimap_quest_marker(img) if hud["in_world_hud"] else None
    m3d = detect_quest_marker_3d(img, use_ocr=use_ocr) if hud["in_world_hud"] else None
    f_prompt = read_interact_prompt(img) if hud["in_world_hud"] else {"has_interact_f": False, "primary": "", "category": "none"}
    return {
        "hud": hud,
        "heading_deg": minimap.estimate_player_heading(img) if hud["in_world_hud"] else None,
        "tracker": tracker,
        "minimap_quest": mm_quest,
        "marker_3d": m3d,
        "interact_f": f_prompt,
        "has_skip": has_dialog_skip_button(img),
        "is_handover": is_handover_panel(img),
    }


def _parse_quest_list_rows(items: List[Dict[str, object]]) -> List[Dict[str, object]]:
    """Group left-list OCR items into (title, region, x, y) quest rows (row pitch ~74px at 1080p)."""
    # Sort top-to-bottom
    ordered = sorted(items, key=lambda it: float(it["center"][1]))  # type: ignore[index]
    rows: List[Dict[str, object]] = []
    for it in ordered:
        text = str(it["text"]).strip()
        if not text:
            continue
        cx, cy = float(it["center"][0]), float(it["center"][1])  # type: ignore[index]
        # Region subtitle sits ~24px directly below the quest title
        if rows and (0 < (cy - float(rows[-1]["y"])) <= 36.0) and not rows[-1]["region"]:
            rows[-1]["region"] = text
            rows[-1]["click_y"] = round(0.5 * (float(rows[-1]["y"]) + cy), 1)
        else:
            rows.append(
                {
                    "title": text,
                    "region": "",
                    "x": round(cx, 1),
                    "y": round(cy, 1),
                    "click_x": 360.0,
                    "click_y": round(cy + 10.0, 1),
                }
            )
    return rows


def _open_quest_journal_tab(gw, tab: str = "side") -> Dict[str, object]:
    """Press J to open Quest Journal and switch to the requested tab ('side' = 长路余音)."""
    ctl.tap("j", hold=0.06, after=1.0)
    img = capture_client(gw=gw)
    tab_key_map = {
        "main": ("quest_tab_main", "星之旅谣"),
        "companion": ("quest_tab_companion", "偕绊任务"),
        "side": ("quest_tab_side", "长路余音"),
        "event": ("quest_tab_event", "活动任务"),
    }
    pt_name, cn_label = tab_key_map.get(tab.lower(), ("quest_tab_side", "长路余音"))

    # Check if already on target tab via bottom bar OCR
    already_on = False
    if is_ocr_available():
        bt = ocr_roi(img, roi=QUEST_BOTTOM_TABS_ROI, min_score=0.45, anchor="bc")
        if any(cn_label in str(it["text"]) for it in bt["items"]):
            already_on = True

    if not already_on:
        x, y, _ = coords.UI_POINTS[pt_name]
        ctl.mouse_click_client(x, y, hold=0.06, gw=gw)
        time.sleep(0.75)
        img = capture_client(gw=gw)
        # If Tab 4 was expanded, Tab 3 sits slightly left (~936, 984)
        if tab.lower() == "side" and is_ocr_available():
            bt2 = ocr_roi(img, roi=QUEST_BOTTOM_TABS_ROI, min_score=0.45, anchor="bc")
            if not any(cn_label in str(it["text"]) for it in bt2["items"]):
                ctl.mouse_click_client(936, 984, hold=0.06, gw=gw)
                time.sleep(0.75)
                img = capture_client(gw=gw)
    return {"img": img, "tab": tab, "label": cn_label}


def quest_list(
    tab: str = "side",
    scroll_pages: int = 2,
    keep_open: bool = False,
) -> Dict[str, object]:
    """Open Quest Journal (J), read all visible quests across scroll pages, and optionally close."""
    gw = ensure_focus()
    opened = _open_quest_journal_tab(gw, tab=tab)
    img = opened["img"]

    all_quests: List[Dict[str, object]] = []
    seen_titles: set[str] = set()
    for page in range(max(1, scroll_pages)):
        if page > 0:
            ctl.mouse_drag_client(360, 750, 360, 200, duration=0.45, gw=gw)
            time.sleep(0.55)
            img = capture_client(gw=gw)
        res = ocr_roi(img, roi=QUEST_LIST_ROI, min_score=0.40, anchor="tl")
        rows = _parse_quest_list_rows(res["items"])
        new_added = 0
        for row in rows:
            t = str(row["title"])
            if t not in seen_titles:
                seen_titles.add(t)
                row["page"] = page
                all_quests.append(row)
                new_added += 1
        if page > 0 and new_added == 0:
            break

    detail_res = ocr_roi(img, roi=QUEST_DETAIL_ROI, min_score=0.45, anchor="center")
    detail_lines = [str(it["text"]).strip() for it in detail_res["items"] if str(it["text"]).strip()]

    if not keep_open:
        ctl.tap("esc", hold=0.06, after=0.7)

    return {
        "ok": True,
        "tab": tab,
        "count": len(all_quests),
        "quests": all_quests,
        "selected_detail": detail_lines,
    }


def _fuzzy_quest_match(query: str, text: str) -> float:
    """Return match score in [0, 1]; 1.0 for exact substring, else character-overlap ratio for 720p OCR typos."""
    q = query.strip().lower()
    t = text.strip().lower()
    if not q or not t:
        return 0.0
    if q in t:
        return 1.0
    # Character recall (tolerates 1-2 OCR confusions like 篝->菁 or 咩->吖)
    q_chars = [c for c in q if not c.isspace()]
    if not q_chars:
        return 0.0
    hits = sum(1 for c in q_chars if c in t)
    return hits / float(len(q_chars))


def quest_track(
    query: str = "",
    tab: str = "side",
    keep_map: bool = False,
    max_pages: int = 3,
    row: Optional[int] = None,
) -> Dict[str, object]:
    """Open Quest Journal (J), find quest matching ``query`` (or 1-based ``row``), track it, and return to world (or map)."""
    gw = ensure_focus()
    opened = _open_quest_journal_tab(gw, tab=tab)
    img = opened["img"]

    matched_row: Optional[Dict[str, object]] = None
    best_fuzzy: Optional[Tuple[float, Dict[str, object]]] = None
    if row is not None and int(row) >= 1:
        # Deterministic 1-based row click on page 0 (row pitch ~74px, top row center y~159)
        cy = 159.5 + (int(row) - 1) * 73.5
        matched_row = {"title": f"row_{int(row)}", "region": "", "x": 360.0, "y": cy, "click_x": 360.0, "click_y": cy}
    else:
        for page in range(max(1, max_pages)):
            if page > 0:
                ctl.mouse_drag_client(360, 750, 360, 200, duration=0.45, gw=gw)
                time.sleep(0.55)
                img = capture_client(gw=gw)
            res = ocr_roi(img, roi=QUEST_LIST_ROI, min_score=0.35, anchor="tl")
            rows = _parse_quest_list_rows(res["items"])
            for r in rows:
                hay = str(r["title"]) + " " + str(r["region"])
                sc = _fuzzy_quest_match(query, hay)
                if sc >= 1.0:
                    matched_row = r
                    break
                if sc >= 0.65 and (best_fuzzy is None or sc > best_fuzzy[0]):
                    best_fuzzy = (sc, r)
            if matched_row is not None:
                break
            if best_fuzzy is not None and page == 0:
                # Accept strong fuzzy match on page 0 immediately
                matched_row = best_fuzzy[1]
                break
        if matched_row is None and best_fuzzy is not None:
            matched_row = best_fuzzy[1]

    if matched_row is None:
        ctl.tap("esc", hold=0.06, after=0.6)
        return {"ok": False, "query": query, "reason": "quest_not_found"}

    # Click matched quest row
    ctl.mouse_click_client(float(matched_row["click_x"]), float(matched_row["click_y"]), hold=0.06, gw=gw)
    time.sleep(0.55)
    img_sel = capture_client(gw=gw)

    detail_res = ocr_roi(img_sel, roi=QUEST_DETAIL_ROI, min_score=0.45, anchor="center")
    detail_lines = [str(it["text"]).strip() for it in detail_res["items"] if str(it["text"]).strip()]

    btn_res = ocr_roi(img_sel, roi=QUEST_BTN_ROI, min_score=0.40, anchor="br")
    btn_text = " ".join(str(it["text"]) for it in btn_res["items"])
    already_tracked = "取消追踪" in btn_text

    if not already_tracked:
        tx, ty, _ = coords.UI_POINTS["quest_track_btn"]
        ctl.mouse_click_client(tx, ty, hold=0.06, gw=gw)
        time.sleep(1.0)
    elif keep_map:
        px, py, _ = coords.UI_POINTS["quest_map_pin_btn"]
        ctl.mouse_click_client(px, py, hold=0.06, gw=gw)
        time.sleep(1.0)

    if not keep_map:
        # Tracking opens the Adventure Map with right drawer open -> Esc returns to world or Home Ranch HUD
        for _ in range(3):
            cur = capture_client(gw=gw)
            if vision.check_hud_state(cur)["in_world_hud"] or minimap.is_home_ranch(cur):
                break
            ctl.tap("esc", hold=0.06, after=0.65)

    final_img = capture_client(gw=gw)
    return {
        "ok": True,
        "query": query,
        "matched": matched_row,
        "already_tracked": already_tracked,
        "detail": detail_lines,
        "hud_after": vision.check_hud_state(final_img),
    }


def quest_dialog(
    max_steps: int = 25,
    allow_skip: bool = True,
    step_delay: float = 0.85,
) -> Dict[str, object]:
    """Smart quest dialogue/cutscene/handover/skip handler until open-world HUD returns."""
    gw = ensure_focus()
    actions_taken: List[str] = []
    prev_img = None
    static_streak = 0
    loading_streak = 0
    for _ in range(max_steps):
        img = capture_client(gw=gw)
        hud = vision.check_hud_state(img)
        if hud["in_world_hud"] or ((not has_dialog_skip_button(img, use_ocr=False)) and minimap.is_home_ranch(img)):
            return {"ok": True, "in_world_hud": bool(hud["in_world_hud"]), "in_home_ranch": not bool(hud["in_world_hud"]), "steps": len(actions_taken), "actions": actions_taken}
        if hud["loading"]:
            loading_streak += 1
            if loading_streak >= 2:
                # Black-screen narration cards ("向XX解释了...") look like dark loading frames
                # but wait for a click/Space to continue; tapping is harmless on real loading screens.
                ctl.tap("space", hold=0.05, after=0.2)
                ctl.mouse_click_client(960, 820, hold=0.05, gw=gw)
                actions_taken.append("advance_black_card")
                loading_streak = 0
                time.sleep(0.9)
            else:
                time.sleep(1.0)
                actions_taken.append("wait_loading")
            prev_img = None
            static_streak = 0
            continue
        loading_streak = 0
        if prev_img is not None:
            diff = vision.frame_diff(prev_img, img, (180, 120, 1740, 960))
            if diff < 2.0:
                static_streak += 1
            else:
                static_streak = 0
        prev_img = img
        if vision.is_reward_popup(img):
            dx, dy, _ = coords.UI_POINTS["dismiss"]
            ctl.mouse_click_client(dx, dy, hold=0.06, gw=gw)
            actions_taken.append("dismiss_reward")
            time.sleep(0.75)
            continue
        if hud["confirm_dialog"]:
            # Skip-dialog confirm modal: tick '本次登录不再提示' then click '确认'
            nx, ny, _ = coords.UI_POINTS["dialog_skip_no_remind"]
            cx, cy, _ = coords.UI_POINTS["modal_confirm"]
            ctl.mouse_click_client(nx, ny, hold=0.05, gw=gw)
            time.sleep(0.25)
            ctl.mouse_click_client(cx, cy, hold=0.06, gw=gw)
            actions_taken.append("confirm_modal")
            time.sleep(1.1)
            continue
        if is_handover_panel(img):
            sx, sy, _ = coords.UI_POINTS["handover_submit_btn"]
            ctl.mouse_click_client(sx, sy, hold=0.06, gw=gw)
            actions_taken.append("submit_handover")
            time.sleep(1.4)
            continue
        # Escape lore books / static panels if screen stays static across 3 steps (even if dark bg mimics SKIP)
        if static_streak >= 3:
            ctl.tap("esc", hold=0.06, after=0.8)
            actions_taken.append("esc_static_panel")
            static_streak = 0
            continue
        if allow_skip and has_dialog_skip_button(img, use_ocr=False):
            kx, ky, _ = coords.UI_POINTS["dialog_skip_btn"]
            ctl.mouse_click_client(kx, ky, hold=0.06, gw=gw)
            actions_taken.append("click_skip")
            time.sleep(1.1)
            continue
        if has_dialog_choices(img):
            ctl.tap("f", hold=0.06, after=0.3)
            actions_taken.append("select_choice_f")
            time.sleep(step_delay)
            continue
        # Only OCR right-side dialogue options if screen stalled (fast path uses Space/click)
        clicked_choice = False
        if static_streak >= 1 and is_ocr_available():
            opts = ocr_roi(img, roi=DIALOG_OPTIONS_ROI, min_score=0.50, anchor="mr")["items"]
            if opts:
                opts.sort(key=lambda it: float(it["center"][1]))  # type: ignore[index]
                ox, oy = float(opts[0]["center"][0]), float(opts[0]["center"][1])  # type: ignore[index]
                ctl.mouse_click_client(ox, oy, hold=0.06, gw=gw)
                actions_taken.append(f"choice:{opts[0]['text']}")
                clicked_choice = True
                time.sleep(step_delay)
        if not clicked_choice:
            ctl.tap("space", hold=0.05, after=0.2)
            ctl.mouse_click_client(960, 820, hold=0.05, gw=gw)
            actions_taken.append("advance")
            time.sleep(step_delay)

    final_hud = vision.check_hud_state(capture_client(gw=gw))
    return {
        "ok": bool(final_hud["in_world_hud"]),
        "in_world_hud": bool(final_hud["in_world_hud"]),
        "steps": len(actions_taken),
        "actions": actions_taken,
    }


def quest_follow(
    steps: int = 10,
    allow_fly: bool = False,
    allow_combat: bool = True,
    auto_dialog: bool = True,
    allow_skip: bool = True,
    snap_dir: Optional[str] = None,
) -> Dict[str, object]:
    """Closed-loop autonomous follower for the currently tracked side quest."""
    gw = ensure_focus()
    if snap_dir:
        os.makedirs(snap_dir, exist_ok=True)
    log: List[Dict[str, Any]] = []
    stuck_streak = 0
    prev_dist_m: Optional[int] = None

    for step in range(1, steps + 1):
        img = capture_client(gw=gw)
        if snap_dir:
            img.save(os.path.join(snap_dir, f"qf_{step:02d}.png"))
        hud = vision.check_hud_state(img)

        if not hud["in_world_hud"]:
            if auto_dialog:
                d_res = quest_dialog(max_steps=15, allow_skip=allow_skip)
                log.append({"step": step, "action": "quest_dialog", "result": d_res})
                if d_res["in_world_hud"]:
                    continue
            log.append({"step": step, "action": "stop_non_hud", "hud": hud})
            break

        if allow_combat and hud["in_combat"]:
            c_res = actions.combat_burst(duration=7.0, switch_chars=False, early_exit=True)
            log.append({"step": step, "action": "combat", "cycles": c_res.get("cycles")})
            continue

        # Check [F] prompt only when [F] pill is actually visible
        f_info = read_interact_prompt(img) if hud["has_interact_f"] else {"has_interact_f": False, "primary": "", "category": "none"}
        m3d = detect_quest_marker_3d(img, use_ocr=True)
        mm_q = minimap.detect_minimap_quest_marker(img)
        dist_m = m3d.get("distance_m") if m3d else None
        is_ambient_prompt = any(k in str(f_info.get("primary", "")) for k in ("商店", "购买", "奇波对决", "织补星律"))

        if f_info["has_interact_f"] and (not is_ambient_prompt) and (dist_m is None or int(dist_m) <= 12) and (
            f_info.get("is_quest_icon")
            or f_info.get("category") in ("quest", "chest", "facility", "star_vein", "collectible")
            or (dist_m is not None and int(dist_m) <= 5)
        ):
            ctl.tap("f", hold=0.06, after=1.2)
            after_f = capture_client(gw=gw)
            if not vision.check_hud_state(after_f)["in_world_hud"] and auto_dialog:
                d_res = quest_dialog(max_steps=18, allow_skip=allow_skip)
                log.append({"step": step, "action": "interact_and_dialog", "prompt": f_info["primary"], "dialog": d_res})
                stuck_streak = 0
                continue
            log.append({"step": step, "action": "interact_f", "prompt": f_info["primary"]})
            continue

        if hud["is_flying"] and dist_m is not None and int(dist_m) < 42:
            nav.safe_land()
            log.append({"step": step, "action": "auto_land_near_target", "dist_m": int(dist_m)})
            continue

        # If far (>=55m) and --fly enabled with minimap bearing, fly fast toward target
        if allow_fly and mm_q is not None and dist_m is not None and int(dist_m) >= 55:
            bearing = float(mm_q["bearing_deg"])
            fly_s = max(1.6, min(3.4, int(dist_m) / 36.0))
            f_res = nav.fly_to_bearing(bearing, fly_sec=fly_s, climb_sec=1.6, boost=True, land=True)
            log.append({"step": step, "action": "fly_3d_quest", "dist_m": int(dist_m), "bearing": bearing, "ok": f_res.get("ok")})
            continue

        # If 3D marker is visible, steer directly toward it
        if m3d is not None:
            mx = float(m3d["x"])
            my = float(m3d["y"])
            dm = int(dist_m) if dist_m is not None else 18

            # Marker behind camera (bottom of viewport) -> 180 turn (guard against consecutive flips when target is below)
            last_was_180 = bool(log and log[-1].get("action") == "turn_180_behind")
            if my > 795 and not last_was_180:
                ctl.mouse_move_rel(1120, 0, steps=30, step_delay=0.01)
                time.sleep(0.2)
                log.append({"step": step, "action": "turn_180_behind", "dist_m": dm})
                continue

            # Steer camera toward target:
            # When 3D marker is clearly inside the front viewport (380 < x < 1540, y < 720),
            # steer directly from camera-relative err_x (immune to minimap arrow 180-deg flips on bright roads).
            # Only fall back to minimap compass bearing when the 3D marker is edge-pinned.
            turn_px = 0
            err_x = float(m3d.get("err_x", mx - 960.0))
            edge_pinned = (mx <= 380.0) or (mx >= 1540.0) or (my >= 720.0)
            if edge_pinned and mm_q is not None:
                heading = minimap.estimate_player_heading(img)
                if heading is not None:
                    b_err = ((float(mm_q["bearing_deg"]) - float(heading) + 540.0) % 360.0) - 180.0
                    # Sign-check against edge side so a 180-flipped arrow cannot spin away from the marker
                    if (mx <= 380.0 and b_err > 20.0) or (mx >= 1540.0 and b_err < -20.0):
                        turn_px = -520 if mx <= 380.0 else 520
                    elif abs(b_err) > 25.0:
                        turn_px = int(max(-780, min(780, b_err * 6.0)))
            if turn_px == 0 and abs(err_x) > 95.0:
                turn_px = int(max(-540, min(540, err_x * 0.68)))
            if turn_px != 0:
                steps_t = max(8, abs(turn_px) // 34)
                ctl.mouse_move_rel(turn_px, 0, steps=steps_t, step_delay=0.01)
                time.sleep(0.18)

            # Move toward target (avoid spam_f when passing ambient shops!)
            walk_sec = max(0.55, min(2.6, dm / 7.5))
            sprint = dm >= 12
            if dm <= 4:
                actions.walk("w", duration=0.55, sprint=False, spam_f=(not is_ambient_prompt))
            else:
                actions.walk("w", duration=walk_sec, sprint=sprint, jump=(stuck_streak > 0), spam_f=False)

            img_after = capture_client(gw=gw)
            if not vision.check_hud_state(img_after)["in_world_hud"] and auto_dialog:
                d_res = quest_dialog(max_steps=18, allow_skip=allow_skip)
                log.append({"step": step, "action": "arrived_dialog", "dist_m": dm, "dialog": d_res})
                stuck_streak = 0
                continue

            mm_diff = vision.frame_diff(img, img_after, vision.MINIMAP_DIFF_ROI)
            dist_stalled = (prev_dist_m is not None) and (abs(dm - prev_dist_m) <= 1) and (dm > 4)
            prev_dist_m = dm
            if (mm_diff < 2.8 or dist_stalled) and dm > 4:
                stuck_streak += 1
                if allow_fly and stuck_streak >= 2 and dm >= 12 and mm_q is not None:
                    bearing = float(mm_q["bearing_deg"])
                    actions.walk("s", duration=0.45)
                    f_res = nav.fly_to_bearing(bearing, fly_sec=max(1.0, min(2.2, dm / 24.0)), climb_sec=2.3, boost=False, land=True)
                    log.append({"step": step, "action": "fly_unstuck_hop", "dist_m": dm, "bearing": bearing, "ok": f_res.get("ok")})
                    stuck_streak = 0
                else:
                    strafe = "a" if stuck_streak % 2 == 1 else "d"
                    actions.walk("w", duration=0.55, jump=True)
                    actions.walk("s", duration=0.40)
                    actions.walk(strafe, duration=0.90, jump=True)
                    actions.walk("w", duration=0.28)
                    log.append({"step": step, "action": "move_3d_unstuck", "dist_m": dm, "mm_diff": round(mm_diff, 2), "dist_stalled": dist_stalled, "strafe": strafe})
            else:
                stuck_streak = 0
                log.append({"step": step, "action": "move_3d", "dist_m": dm, "turn_px": turn_px, "sec": round(walk_sec, 2)})
            continue

        # Fallback to minimap blue lotus bearing
        if mm_q is not None:
            bearing = float(mm_q["bearing_deg"])
            dist_px = float(mm_q["dist_px"])
            if allow_fly and dist_px >= 46.0:
                f_res = nav.fly_to_bearing(bearing, fly_sec=2.6, climb_sec=1.8, boost=True, land=True)
                log.append({"step": step, "action": "fly_minimap_quest", "bearing": bearing, "dist_px": dist_px, "ok": f_res.get("ok")})
            else:
                sec = max(1.2, min(3.2, dist_px / 18.0))
                g_res = nav.approach_poi(bearing, walk_sec=sec, sprint=True, spam_f=(dist_px < 18.0))
                log.append({"step": step, "action": "goto_minimap_quest", "bearing": bearing, "dist_px": dist_px, "sec": round(sec, 2), "turned_dx": g_res.get("turned_dx")})
            continue

        # Neither 3D marker nor minimap marker visible -> check for time-adjust hint ("前往调整时间"), else stop cleanly
        trk = read_hud_quest_tracker(img)
        hint_all = " ".join(
            [str(trk.get("region_hint", "")), str(trk.get("side_objective", "")), " ".join(trk.get("lines", []))]
        )
        if "调整时间" in hint_all:
            ctl.tap("v", hold=0.06, after=1.15)
            tx, ty, _ = coords.UI_POINTS["time_adjust_confirm_btn"]
            ctl.mouse_click_client(tx, ty, hold=0.06, gw=gw)
            time.sleep(4.5)
            log.append({"step": step, "action": "adjust_time_v", "tracker": trk})
            continue
        log.append({"step": step, "action": "no_marker_visible", "tracker": trk})
        break

    final_status = quest_status()
    return {
        "ok": True,
        "steps_run": len(log),
        "log": log,
        "status_after": final_status,
    }


def quest_warp(query: Optional[str] = None, timeout: float = 22.0, row: Optional[int] = None) -> Dict[str, object]:
    """Fast-travel to the nearest active Star Vein for the tracked quest (or ``query`` / ``row``).

    - Cross-region quests: presses ``V`` (or ``quest_track(query, keep_map=True)``) -> clicks
      ``前往 (1560, 1005)`` -> confirms ``确认 (1245, 660)`` -> waits for open-world HUD.
    - Same-region quests: opens the map centered on the quest, detects the nearest active
      ``star_vein_active`` icon to the map viewport center ``(720, 540)``, and teleports to it.
    """
    from . import world_ops
    from .screen_semantics import detect_world_map_pois

    gw = ensure_focus()
    if query or row is not None:
        t_res = quest_track(query or "", keep_map=True, row=row)
        if not t_res.get("ok"):
            return t_res
    else:
        ctl.tap("v", hold=0.06, after=1.1)
        if vision.check_hud_state(capture_client(gw=gw))["in_world_hud"]:
            # Same-region: V only showed 3D guide; open J -> side tab -> map pin button
            _open_quest_journal_tab(gw, tab="side")
            px, py, _ = coords.UI_POINTS["quest_map_pin_btn"]
            ctl.mouse_click_client(px, py, hold=0.06, gw=gw)
            time.sleep(1.1)

    img_map = capture_client(gw=gw)
    if vision.check_hud_state(img_map)["in_world_hud"]:
        return {"ok": False, "reason": "map_did_not_open"}

    # Try clicking '前往' (1560, 1005) — triggers cross-region warp confirm dialog if in another region
    gx, gy, _ = coords.UI_POINTS["map_quest_goto_btn"]
    ctl.mouse_click_client(gx, gy, hold=0.06, gw=gw)
    time.sleep(1.2)
    img_after_goto = capture_client(gw=gw)
    hud_goto = vision.check_hud_state(img_after_goto)

    if hud_goto["confirm_dialog"]:
        cx, cy, _ = coords.UI_POINTS["modal_confirm"]
        ctl.mouse_click_client(cx, cy, hold=0.06, gw=gw)
        wait_res = world_ops.wait_for_hud(timeout=timeout)
        return {"ok": bool(wait_res.get("ok")), "mode": "cross_region_goto", "wait": wait_res}

    if hud_goto["in_world_hud"]:
        # Clicking 前往 in same region closed map (marker is nearby)
        return {"ok": True, "mode": "same_region_closed_map"}

    # Still on map (same region, drawer closed or still open): find nearest active Star Vein to center (720, 540)
    pois = detect_world_map_pois(img_after_goto, use_ocr=False)
    veins = [p for p in pois if p.get("kind") == "star_vein_active" and p.get("safe_click", True)]
    if not veins:
        # Close map cleanly
        for _ in range(2):
            if vision.check_hud_state(capture_client(gw=gw))["in_world_hud"]:
                break
            ctl.tap("esc", hold=0.06, after=0.6)
        return {"ok": False, "mode": "same_region_no_vein", "pois_found": len(pois)}

    veins.sort(key=lambda p: (float(p["x"]) - 720.0) ** 2 + (float(p["y"]) - 540.0) ** 2)
    nearest = veins[0]
    tp_res = world_ops.map_teleport(float(nearest["x"]), float(nearest["y"]), map_open=True, timeout=timeout)
    return {"ok": bool(tp_res.get("ok")), "mode": "nearest_star_vein", "vein": nearest, "teleport": tp_res}


__all__ = [
    "DIALOG_AUTO_ROI",
    "DIALOG_CHOICE_PILL_ROI",
    "DIALOG_OPTIONS_ROI",
    "DIALOG_SKIP_ROI",
    "QUEST_BTN_ROI",
    "QUEST_DETAIL_ROI",
    "QUEST_HUD_ROI",
    "QUEST_LIST_ROI",
    "detect_quest_marker_3d",
    "has_dialog_choices",
    "has_dialog_skip_button",
    "is_handover_panel",
    "quest_dialog",
    "quest_follow",
    "quest_list",
    "quest_status",
    "quest_track",
    "quest_warp",
    "read_hud_quest_tracker",
]
