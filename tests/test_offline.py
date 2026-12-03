"""Offline regression tests for vision.py, nav.py, and coop.py using UID-masked real AzurPromilia frames."""
from __future__ import annotations

import os
import sys
import tempfile

import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from azp import coop, detector, nav, navmesh, ocr_tpl, vision  # noqa: E402

SNAPS = os.path.join(ROOT, "snaps")


def _load(name: str) -> Image.Image:
    p = os.path.join(SNAPS, name)
    assert os.path.isfile(p), f"Missing fixture: {p}"
    return Image.open(p)


def _assert_uid_masked(im: Image.Image, name: str) -> None:
    arr = np.asarray(im.convert("RGB"))
    h, w = arr.shape[:2]
    x1 = int(round(83.0 / 1440.0 * w))
    y1 = int(round(781.0 / 810.0 * h))
    x2 = int(round(266.0 / 1440.0 * w))
    box = arr[y1:h, x1:x2]
    assert float(box.std()) < 10.0, f"Unmasked UID detected in {name}: std={box.std():.2f}"


def run_tests() -> None:
    # 1. Open-world HUD detection on normal exploration frame
    st_world = vision.check_hud_state(_load("lake_puz2.png"))
    assert st_world["in_world_hud"] is True, st_world
    assert st_world["loading"] is False, st_world
    assert st_world["in_combat"] is False, st_world

    # 2. Loading screen detection on AzurPromilia dark-navy night & warm-cream daytime banners
    st_load = vision.check_hud_state(_load("xinya_arrived.png"))
    assert st_load["loading"] is True, st_load
    assert st_load["in_world_hud"] is False, st_load
    day_load = Image.new("RGB", (1920, 1080), (60, 120, 80))
    day_load.paste(Image.new("RGB", (1920, 300), (235, 232, 224)), (0, 780))
    assert vision.is_loading_screen(day_load) is True

    # 2b. Cream/white full-screen modal (e.g. Y 星之旅录 / 山谷秘藏) must NOT falsely trigger in_world_hud or near_kibo_puzzle
    cream_modal = Image.new("RGB", (1920, 1080), (228, 224, 212))
    mdr = ImageDraw.Draw(cream_modal)
    # Paint golden milestone badge over bottom-right Q-slot area to verify Q-glow is gated on real open-world HUD
    mdr.ellipse([1605, 945, 1690, 1030], fill=(245, 220, 145), outline=(60, 50, 40), width=4)
    st_modal = vision.check_hud_state(cream_modal)
    assert st_modal["in_world_hud"] is False and st_modal["near_kibo_puzzle"] is False, st_modal

    # 2c. High-altitude flight HUD detection: Q combat slot hidden over smooth sky, G card slot + [Ctrl] descent pill present
    fly_hud = Image.new("RGB", (1920, 1080), (95, 140, 185))
    fdr = ImageDraw.Draw(fly_hud)
    # Dark surround + bright white HP bar (y=996..1006, x=830..1090)
    fdr.rectangle([820, 970, 1100, 1035], fill=(28, 36, 48))
    fdr.rectangle([830, 996, 1090, 1006], fill=(240, 244, 248))
    # High-contrast G Star-Bond card icon (x=1158..1202, y=972..1025)
    fdr.rectangle([1158, 972, 1202, 1025], fill=(20, 24, 30))
    fdr.rectangle([1166, 980, 1194, 1016], fill=(235, 240, 245))
    # Right-hand [Ctrl] white keycap pill for 降低高度 (x=1812..1864, y=591..619)
    fdr.rectangle([1816, 594, 1860, 616], fill=(242, 245, 248))
    st_fly = vision.check_hud_state(fly_hud)
    assert st_fly["in_world_hud"] is True and st_fly["is_flying"] is True and st_fly["hazard_vignette"] is False, st_fly
    assert st_world["is_flying"] is False and st_world["hazard_vignette"] is False, st_world

    # 2d. Subtitle-proof bounded is_flying: NPC subtitles hide [Ctrl] pill, but "Space"+"Shift" captions stay in [0.055..0.145]/[0.045..0.135].
    # Meanwhile bright sunlit grass/flowers (>0.145 white ratio) behind bottom-right ground buttons must NOT false-trigger is_flying.
    sub_fly = fly_hud.copy()
    sdr = ImageDraw.Draw(sub_fly)
    # Erase [Ctrl] pill as if hidden by NPC subtitle
    sdr.rectangle([1810, 588, 1868, 622], fill=(95, 140, 185))
    # Draw dark bottom-right background + ~7.5% white "Space" text & ~6.2% white "Shift" text
    sdr.rectangle([1715, 1028, 1885, 1056], fill=(32, 42, 52))
    sdr.rectangle([1732, 1038, 1772, 1041], fill=(235, 240, 245))  # 40*3 / (68*24) = 0.0735
    sdr.rectangle([1828, 1038, 1862, 1041], fill=(235, 240, 245))  # 34*3 / (68*24) = 0.0625
    st_sub_fly = vision.check_hud_state(sub_fly)
    assert st_sub_fly["in_world_hud"] is True and st_sub_fly["is_flying"] is True, st_sub_fly

    sunlit_ground = sub_fly.copy()
    gdr = ImageDraw.Draw(sunlit_ground)
    # Flood bottom-right button caption area with bright sunlit grass/white flowers (ratio >> 0.145)
    gdr.rectangle([1718, 1030, 1882, 1054], fill=(235, 240, 238))
    st_sunlit = vision.check_hud_state(sunlit_ground)
    assert st_sunlit["in_world_hud"] is True and st_sunlit["is_flying"] is False, st_sunlit

    # 2e. Environmental DoT hazard detection (HP bar crimson damage chunk while not in combat, e.g. 迹影崖谷 -389 HP/s)
    haz_hud = fly_hud.copy()
    hdr = ImageDraw.Draw(haz_hud)
    hdr.rectangle([920, 996, 1020, 1006], fill=(215, 50, 55))
    st_haz = vision.check_hud_state(haz_hud)
    assert st_haz["in_world_hud"] is True and st_haz["hazard_vignette"] is True, st_haz

    # 2f. [F] prompt classification: locked facilities ("建造"/"修复") vs already-built facilities ("元素祭坛"/"采集小屋"/"星辉矿场"/"伐木场")
    assert ocr_tpl._classify_interact_text("建造") == "facility"
    assert ocr_tpl._classify_interact_text("修复增效设施") == "facility"
    assert ocr_tpl._classify_interact_text("元素祭坛") == "built_facility"
    assert ocr_tpl._classify_interact_text("元素察坛") == "built_facility"
    assert ocr_tpl._classify_interact_text("星辉矿场") == "built_facility"
    assert ocr_tpl._classify_interact_text("缘岩山地采集小屋") == "built_facility"
    assert ocr_tpl._classify_interact_text("伐木场") == "built_facility"
    assert ocr_tpl._classify_interact_text("风铜矿") == "gather"

    # 3. [F] interact pill detection on real mining prompt
    has_f, ratio = vision.detect_interact_prompt(_load("back_world.png"))
    assert has_f is True and ratio > 0.35, (has_f, ratio)

    # 4. Kibo puzzle Q-glow detection
    st_puz = vision.check_hud_state(_load("kibo_puz3.png"))
    assert st_puz["near_kibo_puzzle"] is True, st_puz

    # 5. Minimap player heading (bitmap-IoU silhouette matcher) & POI cluster detection
    im_poi = _load("lake_puz2.png")
    heading = nav.estimate_player_heading(im_poi)
    pois = nav.detect_minimap_pois(im_poi)
    assert heading is not None and (320 <= heading <= 360 or 0 <= heading <= 20), heading
    assert len(pois) >= 1 and 250 <= pois[0]["bearing_deg"] <= 295, pois

    # 5b. Full 8-bearing chevron IoU accuracy (no 180-deg flips) + symmetric blob rejection
    from azp import minimap as _mm

    for target_deg in (0, 45, 90, 135, 180, 225, 270, 315):
        arr_h = Image.new("RGB", (1920, 1080), (35, 70, 40))
        rad_h = np.deg2rad(target_deg)
        verts = []
        for vx, vy in ((0.0, -8.5), (6.5, 7.5), (0.0, 3.8), (-6.5, 7.5)):
            rx = vx * float(np.cos(rad_h)) - vy * float(np.sin(rad_h))
            ry = vx * float(np.sin(rad_h)) + vy * float(np.cos(rad_h))
            verts.append((_mm.MM_CX + rx, _mm.MM_CY + ry))
        ImageDraw.Draw(arr_h).polygon(verts, fill=(245, 205, 72))
        est = _mm.estimate_player_heading(arr_h)
        assert est is not None, target_deg
        err = abs((est - target_deg + 180.0) % 360.0 - 180.0)
        assert err <= 6.0, (target_deg, est, err)

    blob_im = Image.new("RGB", (1920, 1080), (35, 70, 40))
    ImageDraw.Draw(blob_im).ellipse(
        [_mm.MM_CX - 6, _mm.MM_CY - 6, _mm.MM_CX + 6, _mm.MM_CY + 6], fill=(245, 205, 72)
    )
    assert _mm.estimate_player_heading(blob_im) is None, "Symmetric circular blob should be rejected"

    # 6. Home Ranch, confirm dialog & night-time dark grass non-loading check
    im_home = _load("home_ranch.png")
    im_unlock = _load("home_ranch_unlock.png")
    im_confirm = _load("home_exit_confirm.png")
    im_night = _load("home_night_grass.png")

    assert coop.is_home_ranch(im_home) is True
    assert coop.is_home_ranch(im_unlock) is True
    assert coop.is_confirm_dialog(im_confirm) is True
    assert vision.check_hud_state(im_confirm)["confirm_dialog"] is True
    assert coop.is_confirm_dialog(im_poi) is False
    st_night = vision.check_hud_state(im_night)
    assert st_night["loading"] is False and st_night["in_world_hud"] is False, st_night
    assert coop.is_home_ranch(im_night) is True
    assert coop.is_home_ranch(im_poi) is False
    assert coop.is_home_ranch(_load("xinya_arrived.png")) is False

    # 7. Ensure all committed fixtures have masked UID boxes & mask_uid_image works in memory
    for fname in (
        "lake_puz2.png",
        "xinya_arrived.png",
        "back_world.png",
        "kibo_puz3.png",
        "home_ranch.png",
        "home_ranch_unlock.png",
        "home_exit_confirm.png",
        "home_night_grass.png",
    ):
        _assert_uid_masked(_load(fname), fname)

    dummy = Image.new("RGB", (1920, 1080), (240, 240, 240))
    res_mask = vision.mask_uid_image(dummy)
    assert res_mask["uid_box"] == [107, 1037, 363, 1080], res_mask

    # 8. 2.5D world-map costmap baking, A* ground vs fly, online obstacle replanning & 3D portal edges
    syn = Image.new("RGB", (1920, 1080), (42, 86, 42))  # Flat green grass
    dr = ImageDraw.Draw(syn)
    # Paint a large blue lake blocking the direct horizontal line y=400..700, x=750..1150
    dr.rectangle([750, 380, 1150, 720], fill=(70, 155, 165))
    # Paint a beige dirt road curving north around the lake (y=260)
    dr.line([(400, 540), (620, 260), (1280, 260), (1460, 540)], fill=(166, 164, 108), width=26)
    # Paint a red World Boss danger marker south of the lake
    dr.ellipse([900, 790, 990, 880], fill=(225, 55, 50))
    # Draw synthetic yellow --grid overlay lines to verify gridline stripping
    for gx in range(160, 1920, 160):
        dr.line([(gx, 0), (gx, 1080)], fill=(235, 235, 40), width=1)

    cmap = navmesh.CostMap25D.bake_from_image(syn, name="unit_test_map", cell_size=10)
    stats = cmap.terrain_stats()
    assert stats["water_pct"] > 5.0 and stats["road_pct"] > 0.5 and stats["boss_pct"] > 0.3, stats

    # Ground path from west (420, 540) to east (1440, 540) must detour north via the road & avoid the lake
    p_ground = cmap.find_path((420, 540), (1440, 540), mode="ground")
    assert p_ground["ok"] is True and len(p_ground["waypoints"]) >= 3, p_ground
    min_y_ground = min(wp[1] for wp in p_ground["waypoints"])
    assert min_y_ground < 360.0, f"Expected ground path to route north around lake, got {p_ground['waypoints']}"

    # Fly path goes straight across the lake with much lower cost
    p_fly = cmap.find_path((420, 540), (1440, 540), mode="fly")
    assert p_fly["ok"] is True and p_fly["total_cost"] < p_ground["total_cost"], (p_fly, p_ground)

    # Stamp an online obstacle directly on the northern road bridge (950, 260) -> A* must detour around it
    cmap.memory.record_obstacle(950, 260, radius=70, penalty=45.0, reason="fallen_tree")
    p_detour = cmap.find_path((420, 540), (1440, 540), mode="ground")
    assert p_detour["ok"] is True
    # Verify no waypoint lands right inside the blocked spot (950, 260)
    assert all(
        ((wp[0] - 950) ** 2 + (wp[1] - 260) ** 2) ** 0.5 > 35.0 for wp in p_detour["waypoints"]
    ), p_detour["waypoints"]

    # Add a 3D portal shortcut across the lake -> A* should pick the portal and drastically cut cost
    cmap.memory.add_portal(720, 540, 1180, 540, action="mushroom", cost=2.0, label="lake_bounce")
    p_portal = cmap.find_path((420, 540), (1440, 540), mode="ground")
    assert p_portal["ok"] is True
    assert any(seg["action"] == "mushroom" for seg in p_portal["segments"]), p_portal["segments"]
    assert p_portal["total_cost"] < p_detour["total_cost"]

    # Verify micro-leg merging collapses tiny road bends while keeping portal edges intact
    tiny_wps = [[100.0, 100.0], [110.0, 102.0], [122.0, 105.0], [134.0, 108.0], [220.0, 120.0]]
    merged_segs = cmap.waypoints_to_segments(tiny_wps, ["move", "move", "move", "move"])
    assert len(merged_segs) < len(tiny_wps) - 1, merged_segs

    # Round-trip save/load cache + obstacle memory persistence
    with tempfile.TemporaryDirectory() as tmpdir:
        cmap.save(cache_dir=tmpdir)
        loaded = navmesh.CostMap25D.load("unit_test_map", cache_dir=tmpdir)
        assert len(loaded.memory.obstacles) == 1
        assert len(loaded.memory.portals) == 1
        assert loaded.memory.obstacles[0].reason == "fallen_tree"

    # 10. Part 1: Template matching + RapidOCR + Anomaly detector + World-Map POI extraction
    assert ocr_tpl.is_cv2_available() is True
    assert ocr_tpl.is_ocr_available() is True
    tpls = ocr_tpl.list_templates()
    assert "hud_chest" in tpls and "map_star_vein_active" in tpls and "map_padlock" in tpls, tpls

    # Verify confirm_dialog anomaly detection + OCR on UID-masked home_exit_confirm.png
    anom_confirm = ocr_tpl.detect_screen_anomaly(_load("home_exit_confirm.png"), use_ocr=True)
    assert anom_confirm["anomaly"] == "confirm_dialog", anom_confirm
    assert anom_confirm["action"] == "confirm", anom_confirm

    # Verify [F] prompt OCR on UID-masked back_world.png
    f_info = ocr_tpl.read_interact_prompt(_load("back_world.png"))
    assert f_info["has_interact_f"] is True and len(f_info["options"]) >= 1, f_info

    # Verify normal world frame returns anomaly='normal' quickly
    anom_normal = ocr_tpl.detect_screen_anomaly(_load("lake_puz2.png"), use_ocr=True)
    assert anom_normal["anomaly"] == "normal", anom_normal

    # Verify synthetic map POI matching (paste real templates onto synthetic map and verify detection + bottom-edge flag)
    syn_map = Image.new("RGB", (1920, 1080), (42, 86, 42))
    t_sv = Image.open(os.path.join(ocr_tpl.DEFAULT_TEMPLATES_DIR, "map_star_vein_active.png")).convert("RGB")
    t_lock = Image.open(os.path.join(ocr_tpl.DEFAULT_TEMPLATES_DIR, "map_padlock.png")).convert("RGB")
    syn_map.paste(t_sv, (500, 300))
    syn_map.paste(t_sv, (1200, 910))  # near bottom zoom bar -> safe_click must be False
    syn_map.paste(t_lock, (820, 460))
    mpois = ocr_tpl.detect_world_map_pois(syn_map)
    assert mpois["counts"].get("star_vein_active", 0) == 2, mpois
    assert mpois["counts"].get("facility_locked", 0) == 1, mpois
    low_sv = [p for p in mpois["pois"] if p["kind"] == "star_vein_active" and p["y"] > 885]
    assert len(low_sv) == 1 and low_sv[0]["safe_click"] is False and low_sv[0]["needs_drag_dy"] < 0, low_sv

    # 11. Part 2: ONNX YOLO plugin (letterbox, multi-format decoder, NMS, HybridDetector, CV minigames, dataset pipeline)
    assert detector.is_onnxruntime_available() is True
    rgb_dummy = np.zeros((1080, 1920, 3), dtype=np.uint8)
    blob, scale, pad_xy = detector.letterbox_image(rgb_dummy, new_shape=(640, 640))
    assert blob.shape == (1, 3, 640, 640) and blob.dtype == np.float32
    assert abs(scale - (640.0 / 1920.0)) < 1e-4

    # Test standard Ultralytics YOLOv8/YOLO11 [1, 4+C, N] decode + NMS (2 overlapping chest boxes + 1 wumi box)
    n_cls = len(detector.DEFAULT_CLASSES)
    raw = np.zeros((1, 4 + n_cls, 3), dtype=np.float32)
    # Candidate 0: chest at center (960, 540) in 1920x1080 -> (320, 320) in 640x640 letterbox
    raw[0, 0:4, 0] = [320.0, 320.0, 40.0, 40.0]
    raw[0, 4 + 0, 0] = 0.91
    # Candidate 1: heavily overlapping duplicate chest -> must be suppressed by NMS
    raw[0, 0:4, 1] = [322.0, 321.0, 40.0, 40.0]
    raw[0, 4 + 0, 1] = 0.72
    # Candidate 2: wumi at left side
    raw[0, 0:4, 2] = [100.0, 260.0, 30.0, 34.0]
    raw[0, 4 + 3, 2] = 0.84
    decoded = detector.decode_yolo_output(raw, orig_hw=(1080, 1920), scale=scale, pad_xy=pad_xy)
    assert len(decoded) == 2, decoded
    assert decoded[0].label == "chest" and abs(decoded[0].cx - 960.0) < 4.0 and abs(decoded[0].cy - 540.0) < 4.0
    assert decoded[1].label == "wumi" and detector.steer_target_dx(decoded[1]) < 0

    # Test upgraded anti-crystal race_ring CV detector: accepts ring with white core, rejects giant blue mountain
    syn_race = np.full((1080, 1920, 3), (30, 50, 40), dtype=np.uint8)
    # Giant blue crystal wall on left (no white inner diamond, too big) -> must be rejected
    syn_race[200:500, 120:420] = (40, 165, 240)
    # Real compact blue waypoint ring with bright white inner diamond at (1200, 400)
    syn_race[386:414, 1186:1214] = (35, 165, 245)
    syn_race[394:406, 1194:1206] = (245, 248, 252)
    race_dets = detector.detect_race_rings_cv(syn_race)
    assert len(race_dets) == 1 and abs(race_dets[0].cx - 1200.0) < 12.0, race_dets

    # Test cabbage seed CV detector on BOTH Priority-1 R-sonar blue badge AND Priority-2 glowing lime seed
    syn_cab = np.full((1080, 1920, 3), (55, 115, 50), dtype=np.uint8)
    syn_cab[420:444, 1320:1336] = (205, 248, 70)
    cab_dets = detector.detect_cabbage_seeds_cv(syn_cab)
    assert len(cab_dets) == 1 and abs(cab_dets[0].cx - 1328.0) < 12.0, cab_dets

    syn_sonar = np.full((1080, 1920, 3), (45, 95, 50), dtype=np.uint8)
    # 28x28 electric-blue circular sonar badge with bright white star core at (1400, 340)
    syn_sonar[326:354, 1386:1414] = (20, 175, 250)
    syn_sonar[335:345, 1395:1405] = (248, 250, 255)
    sonar_dets = detector.detect_cabbage_seeds_cv(syn_sonar)
    assert len(sonar_dets) >= 1 and abs(sonar_dets[0].cx - 1400.0) < 12.0 and sonar_dets[0].score >= 0.90, sonar_dets

    # CloudShell 720p night-sky-proof test: reject night sky stars & blue quest flower (R>=82 / B<=180),
    # while still catching H.264-softened R-sonar badges (core ~190..210)
    syn_night = np.full((1080, 1920, 3), (38, 62, 118), dtype=np.uint8)
    syn_night[240:270, 520:550] = (92, 140, 205)   # blue quest flower / sky patch (R>78) -> reject
    syn_night[250:260, 530:540] = (235, 240, 248)  # bright star core inside sky -> reject
    syn_night[520:548, 1280:1308] = (28, 155, 232)  # real 720p electric-blue R-sonar badge
    syn_night[529:539, 1289:1299] = (195, 208, 218)  # 720p H.264-softened white star core
    night_dets = detector.detect_cabbage_seeds_cv(syn_night)
    assert len(night_dets) == 1 and abs(night_dets[0].cx - 1294.0) < 12.0, night_dets

    # 12. CloudShell 1280x720 low-res minimap POI + yellow-arrow chroma-shift recovery + photo_spot + boss HP bar
    syn_cloud = np.full((720, 1280, 3), (48, 88, 52), dtype=np.uint8)
    # Place H.264-softened white POI (RGB ~208, < 228 PC threshold) at minimap (+36, -24) in 1920x1080 -> scaled to 720p
    px_c = int(round((143 + 36) * 1280 / 1920))
    py_c = int(round((121 - 24) * 720 / 1080))
    syn_cloud[py_c - 4 : py_c + 4, px_c - 4 : px_c + 4] = (208, 210, 212)
    # Place H.264 chroma-shifted golden player arrow pointing East (tip toward +x) at minimap center (143, 121)
    cx_c = int(round(143 * 1280 / 1920))
    cy_c = int(round(121 * 720 / 1080))
    syn_cloud[cy_c - 3 : cy_c + 4, cx_c - 4 : cx_c + 2] = (218, 198, 158)  # base (B=158 > 140 PC cap)
    syn_cloud[cy_c - 1 : cy_c + 2, cx_c + 2 : cx_c + 7] = (224, 204, 162)  # pointed east tip
    cloud_img = Image.fromarray(syn_cloud)
    c_pois = nav.detect_minimap_pois(cloud_img)
    assert len(c_pois) >= 1 and 35.0 <= c_pois[0]["bearing_deg"] <= 75.0, c_pois
    c_head = nav.estimate_player_heading(cloud_img)
    assert c_head is not None and (60.0 <= c_head <= 120.0), c_head

    # Photo spot interaction classification
    assert ocr_tpl._classify_interact_text("寻觅潜影") == "photo_spot"
    assert ocr_tpl._classify_interact_text("拍照") == "photo_spot"

    # Top-center World Boss HP bar (y=92..98) triggers in_combat=True
    boss_arr = np.asarray(_load("lake_puz2.png").convert("RGB"), dtype=np.uint8).copy()
    boss_arr[92:98, 720:1180] = (232, 42, 42)
    boss_hud = vision.check_hud_state(Image.fromarray(boss_arr))
    assert boss_hud["in_combat"] is True and boss_hud["enemy_bar_rows"] >= 5, boss_hud

    # 13. Regression tests for live-discovered vision, Kibo wheel, built_facility & Tab-sonar fixes
    from azp import actions as azp_actions
    from azp import poi_hunter

    # 13a. Dark-backdrop '获得' reward spotlight must NOT false-trigger is_loading_screen
    syn_reward = np.full((1080, 1920, 3), (18, 20, 24), dtype=np.uint8)
    syn_reward[440:640, 820:1100] = (185, 185, 190)
    assert vision.is_reward_popup(Image.fromarray(syn_reward)) is True
    assert vision.is_loading_screen(Image.fromarray(syn_reward)) is False

    # 13b. Bright white stone/snow behind HP bar still passes in_world_hud when G-card & Q-slot are rich
    white_stone = np.asarray(_load("lake_puz2.png").convert("RGB"), dtype=np.uint8).copy()
    white_stone[960:1045, 760:1145] = (232, 232, 232)  # bright sunlit stone behind HP bar
    white_stone[998:1004, 835:1085] = (248, 248, 248)  # HP bar itself
    # Inject rich high-contrast texture into G-card slot (y=972..1025, x=1158..1202)
    white_stone[972:1025, 1158:1202] = 20
    white_stone[980:1015, 1166:1194] = (60, 180, 235)
    ws_hud = vision.check_hud_state(Image.fromarray(white_stone))
    assert ws_hud["in_world_hud"] is True and ws_hud["loading"] is False, ws_hud

    # 13c. Stale post-dismount [Ctrl] hint on ground must NOT false-trigger is_flying when Q + ground Shift are active
    stale_ctrl = np.asarray(_load("lake_puz2.png").convert("RGB"), dtype=np.uint8).copy()
    stale_ctrl[591:619, 1812:1864] = (245, 245, 245)   # stale right-hand [Ctrl] white pill
    stale_ctrl[1035:1047, 1642:1654] = (235, 235, 235) # Q keycap caption
    stale_ctrl[1035:1047, 1525:1565] = (235, 235, 235) # ground Shift keycap caption
    sc_hud = vision.check_hud_state(Image.fromarray(stale_ctrl))
    assert sc_hud["in_world_hud"] is True and sc_hud["is_flying"] is False, sc_hud

    # 13d. Built Booster Facility keywords & 9-slot diamond Kibo wheel + dark element
    assert ocr_tpl._classify_interact_text("投食点") == "built_facility"
    assert ocr_tpl._classify_interact_text("采矿场") == "built_facility"
    assert azp_actions.KIBO_WHEEL_SLOTS["dark"] == (1115, 600)
    assert len(azp_actions.KIBO_WHEEL_GRID_SLOTS) == 9

    # 13e. POI skip memory matches nearby unreachable bearings & distinguishes new targets
    skipped = [(45.0, 32.0)]
    assert poi_hunter._is_poi_skipped({"bearing_deg": 52.0, "dist_px": 36.0}, skipped) is True
    assert poi_hunter._is_poi_skipped({"bearing_deg": 180.0, "dist_px": 32.0}, skipped) is False
    assert len(poi_hunter.DEFAULT_SWEEP_BEARINGS) >= 6
    assert callable(poi_hunter.sweep_area)

    # 14. Quest automation, shielded HP bar, minimap blue lotus, 3D marker & CLI registration
    from azp import cli as azp_cli
    from azp import coords as azp_coords
    from azp import minimap as azp_minimap
    from azp import quests as azp_quests

    # 14a. Shielded sky-blue HP bar over bright sunlit plaza stays in_world_hud=True
    shielded = np.asarray(_load("lake_puz2.png").convert("RGB"), dtype=np.uint8).copy()
    shielded[960:1045, 760:1145] = (210, 210, 210)
    shielded[997:1005, 835:1085] = (145, 190, 240)  # sky-blue party shield overlay
    shielded[972:1025, 1158:1202] = 20
    shielded[980:1015, 1166:1194] = (60, 180, 235)
    sh_hud = vision.check_hud_state(Image.fromarray(shielded))
    assert sh_hud["in_world_hud"] is True and sh_hud["hp_bright_ratio"] > 0.45, sh_hud

    # 14b. Minimap blue lotus detector (accepts high white-core lotus, rejects low-white-core blue water)
    mm_syn = np.full((1080, 1920, 3), (45, 65, 50), dtype=np.uint8)
    # Ambient blue water patch to the West (no white core -> rejected)
    mm_syn[112:128, 92:108] = (70, 150, 215)
    # True blue lotus marker to the East-South-East (dx=+42, dy=+18 -> bearing ~113 deg)
    lx, ly = azp_minimap.MM_CX + 42, azp_minimap.MM_CY + 18
    mm_syn[ly - 7 : ly + 8, lx - 7 : lx + 8] = (75, 165, 235)
    mm_syn[ly - 2 : ly + 3, lx - 2 : lx + 3] = (230, 240, 250)  # 25px crisp white core
    mm_q = azp_minimap.detect_minimap_quest_marker(Image.fromarray(mm_syn))
    assert mm_q is not None and 100.0 <= mm_q["bearing_deg"] <= 126.0 and mm_q["white_core"] >= 14, mm_q

    # 14c. 3D floating quest lotus template detection (templates/hud_quest.png)
    hq_path = os.path.join(ROOT, "templates", "hud_quest.png")
    assert os.path.isfile(hq_path), "Missing templates/hud_quest.png"
    hq_arr = np.asarray(Image.open(hq_path).convert("RGB"), dtype=np.uint8)
    syn_q3d = np.full((1080, 1920, 3), (65, 85, 70), dtype=np.uint8)
    th_q, tw_q = hq_arr.shape[:2]
    syn_q3d[400 : 400 + th_q, 1100 : 1100 + tw_q] = hq_arr
    m3d = azp_quests.detect_quest_marker_3d(Image.fromarray(syn_q3d), use_ocr=False)
    assert m3d is not None and m3d["kind"] == "quest" and m3d["score"] >= 0.90, m3d

    # 14d. Dialog SKIP button (dark cutscene + translucent AUTO/SKIP over foliage), choices & handover panel
    syn_skip = np.full((1080, 1920, 3), (95, 135, 60), dtype=np.uint8)
    syn_skip[25:66, 1640:1750] = (72, 84, 54)   # translucent AUTO over green foliage
    syn_skip[25:66, 1760:1895] = (74, 102, 36)  # translucent SKIP over green foliage
    assert azp_quests.has_dialog_skip_button(Image.fromarray(syn_skip), use_ocr=False) is True
    assert azp_quests.has_dialog_skip_button(_load("lake_puz2.png"), use_ocr=False) is False

    syn_choice = np.full((1080, 1920, 3), (75, 82, 95), dtype=np.uint8)
    syn_choice[550:595, 1410:1800] = (232, 234, 238)  # choice pill #1
    syn_choice[610:655, 1410:1800] = (218, 222, 228)  # choice pill #2
    assert azp_quests.has_dialog_choices(Image.fromarray(syn_choice)) is True
    assert azp_quests.has_dialog_choices(_load("lake_puz2.png")) is False

    syn_hand = np.full((1080, 1920, 3), (45, 50, 58), dtype=np.uint8)
    syn_hand[260:780, 1280:1870] = (235, 235, 232)  # white translucent handover panel
    syn_hand[880:950, 1370:1825] = (38, 42, 46)     # dark 提交 button
    assert azp_quests.is_handover_panel(Image.fromarray(syn_hand)) is True
    assert azp_quests.is_handover_panel(_load("lake_puz2.png")) is False

    # 14e. Fuzzy quest title matching, row grouping & new quest UI coordinates + CLI parsers
    assert azp_quests._fuzzy_quest_match("燃起篝火", "燃起篝火的准备") == 1.0
    assert azp_quests._fuzzy_quest_match("燃起篝火", "燃起菁火的准备") >= 0.75
    rows_parsed = azp_quests._parse_quest_list_rows(
        [
            {"text": "甘泉的恩惠", "center": [355.0, 147.0]},
            {"text": "弗利斯城邦", "center": [345.0, 171.0]},
            {"text": "指鹿为友", "center": [345.0, 221.0]},
        ]
    )
    assert len(rows_parsed) == 2 and rows_parsed[0]["region"] == "弗利斯城邦", rows_parsed
    for k in (
        "quest_tab_side",
        "quest_track_btn",
        "map_quest_goto_btn",
        "dialog_skip_btn",
        "handover_submit_btn",
        "time_adjust_confirm_btn",
        "photo_shutter_btn",
        "map_unaccepted_track_btn",
    ):
        assert k in azp_coords.UI_POINTS, f"Missing UI_POINT {k}"
    parser = azp_cli.build_parser()
    for argv in (
        ["quest-status", "--no-ocr"],
        ["quest-list", "--tab", "side", "--pages", "2"],
        ["quest-track", "--row", "1"],
        ["quest-dialog", "--max-steps", "10"],
        ["quest-follow", "--steps", "5", "--fly"],
        ["quest-warp", "--row", "1"],
    ):
        ns = parser.parse_args(argv)
        assert callable(ns.func), argv

    # Test HybridDetector fallback + dataset scaffold + prelabel round-trip in temp dir
    hd = detector.HybridDetector(model_path=None)
    assert hd.backend_name == "hybrid_cv_template"
    hres = hd.detect(syn_race, classes=("race_ring",))
    assert hres["ok"] is True and hres["count"] == 1, hres

    with tempfile.TemporaryDirectory() as ds_dir:
        ds_info = detector.init_yolo_dataset(out_dir=ds_dir, snaps_dir=SNAPS, max_images=6, mask_uid=True)
        assert ds_info["ok"] is True and os.path.isfile(ds_info["data_yaml"]), ds_info
        pre_info = detector.prelabel_yolo_dataset(dataset_dir=ds_dir, min_score=0.75)
        assert pre_info["ok"] is True, pre_info

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(
        "ALL_OFFLINE_TESTS_PASSED",
        {
            "heading": heading,
            "poi0": pois[0],
            "f_ratio": ratio,
            "f_ocr": f_info["primary"],
            "nav_ground_ms": p_ground["elapsed_ms"],
            "nav_ground_wps": len(p_ground["waypoints"]),
            "templates": len(tpls),
            "ort_providers": detector.available_providers(),
        },
    )


if __name__ == "__main__":
    run_tests()
