#!/usr/bin/env python3
"""Offline regression test suite for AZP Web Cloud Game toolkit (upstream v2 parity).

Validates responsive coordinate mapping, vision v2 HUD/loading/confirm/UID-masking,
minimap heading & POI clustering, 2.5D A* navmesh baking & planning, template
matching + anomaly classification, hybrid/YOLO decoding, and minigame CV against
UID-masked real cloud-game fixtures without touching Chrome.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from azp_macos import coords, detector, input_ctl, minigames, nav, navmesh, ocr_tpl, vision  # noqa: E402

FIXTURES = ROOT / "snaps" / "fixtures"


def load_fixture(name: str) -> np.ndarray:
    p = FIXTURES / name
    assert p.is_file(), f"Missing fixture: {p}"
    return np.array(Image.open(p).convert("RGB"))


def test_responsive_coords() -> None:
    g1080 = coords.CanvasGeometry(1920, 1080, 0, 0, 1920, 1080)
    assert abs(g1080.ui_scale - 1.0) < 1e-6
    assert g1080.map_point(143, 121, "tl") == (143.0, 121.0)
    assert g1080.map_point(1670, 1000, "br") == (1670.0, 1000.0)
    assert g1080.map_point(960, 540, "center") == (960.0, 540.0)

    gmac = coords.CanvasGeometry(1920, 886, 0, 0, 1719, 793)
    assert abs(gmac.ui_scale - (886.0 / 1080.0)) < 1e-6
    hx, hy = gmac.map_point(960, 1000, "bc")
    assert abs(hx - 960.0) < 0.5 and 819.0 <= hy <= 822.0
    vx, vy = gmac.ref_to_css(1876, 46, "tr")
    assert 1680.0 <= vx <= 1692.0 and 30.0 <= vy <= 38.0

    g43 = coords.CanvasGeometry(1440, 1080, 0, 0, 1440, 1080)
    assert abs(g43.ui_scale - 0.75) < 1e-6
    print("[PASS] test_responsive_coords")


def test_uid_masked_fixtures() -> None:
    """Enforce that all committed fixtures have opaque masked bottom-left UID boxes."""
    for fname in ("open_world.jpg", "world_map.jpg", "loading_screen.jpg", "esc_menu.jpg"):
        img = load_fixture(fname)
        h, w = img.shape[:2]
        x1 = int(round(vision.UID_BOX_NORM[0] * w)) + 4
        y1 = int(round(vision.UID_BOX_NORM[1] * h)) + 4
        x2 = int(round(vision.UID_BOX_NORM[2] * w)) - 4
        y2 = int(round(vision.UID_BOX_NORM[3] * h)) - 4
        patch = img[y1:y2, x1:x2]
        assert float(patch.std()) < 4.0 and float(patch.mean()) < 35.0, f"{fname} UID box is not masked!"
    print("[PASS] test_uid_masked_fixtures")


def test_open_world_and_non_hud() -> None:
    img = load_fixture("open_world.jpg")
    st = vision.analyze_frame(img)
    assert st["in_world_hud"] is True, f"Expected in_world_hud=True, got {st}"
    assert st["loading"] is False
    assert st["confirm_dialog"] is False
    assert st["hp_bar_ratio"] > 0.45 and st["hp_contrast"] > 24.0 and st["skill_std"] > 28.0
    for expected in ("esc", "y", "f2", "p"):
        assert expected in st["red_dots"], f"Missing red dot {expected} in {st['red_dots']}"

    pois = nav.detect_pois(img)
    assert 0.0 <= pois["heading"]["heading_deg"] < 360.0
    assert pois["heading"]["confidence"] > 0.3
    assert len(pois["pois"]) >= 1

    for fname in ("world_map.jpg", "esc_menu.jpg"):
        st_m = vision.analyze_frame(load_fixture(fname))
        assert st_m["in_world_hud"] is False and st_m["loading"] is False

    st_l = vision.analyze_frame(load_fixture("loading_screen.jpg"))
    assert st_l["loading"] is True and st_l["in_world_hud"] is False
    print(f"[PASS] test_open_world_and_non_hud (red_dots={st['red_dots']}, heading={pois['heading']['heading_deg']}°)")


def test_navmesh_25d() -> None:
    wm = Image.open(FIXTURES / "world_map.jpg").convert("RGB")
    cmap = navmesh.CostMap25D.bake_from_image(wm, name="test_sprout", cell_size=6)
    stats = cmap.terrain_stats()
    assert stats["road_pct"] > 3.0 and stats["water_pct"] > 5.0
    plan = cmap.find_path((430, 480), (1500, 500), mode="ground", smooth=True)
    assert plan["ok"] is True and len(plan["segments"]) >= 2

    # Obstacle memory roundtrip
    with tempfile.TemporaryDirectory() as td:
        cmap.memory.record_obstacle(900, 600, radius=24, penalty=20, reason="test_rock")
        cmap.memory.add_portal(500, 500, 600, 520, action="jump", cost=4.0)
        cmap.save(cache_dir=td)
        loaded = navmesh.CostMap25D.load("test_sprout", cache_dir=td)
        assert len(loaded.memory.obstacles) == 1 and len(loaded.memory.portals) == 1
    print(f"[PASS] test_navmesh_25d (segments={len(plan['segments'])}, est_sec={plan['est_sec']})")


def test_ocr_tpl_and_detector() -> None:
    wm = load_fixture("world_map.jpg")
    mpois = ocr_tpl.detect_world_map_pois(wm, use_ocr=False)
    assert mpois["ok"] is True and mpois["count"] >= 1

    ow = load_fixture("open_world.jpg")
    anom = ocr_tpl.detect_screen_anomaly(ow, use_ocr=False)
    assert anom["anomaly"] == "normal"

    # Synthetic white confirm modal over green open-world background
    modal = np.full((1080, 1920, 3), [55, 110, 50], dtype=np.uint8)
    modal[400:620, 500:1420] = 240
    assert vision.is_confirm_dialog(modal) is True
    anom_m = ocr_tpl.detect_screen_anomaly(modal, use_ocr=False)
    assert anom_m["anomaly"] == "confirm_dialog", f"Got {anom_m}"

    # HybridDetector & YOLO output decoder
    det = detector.HybridDetector(model_path=None)
    res = det.detect(ow, classes=("chest", "wumi", "race_ring"))
    assert res["ok"] is True and res["backend"] == "hybrid_cv_template"

    fake_yolo = np.zeros((1, 14, 2), dtype=np.float32)
    fake_yolo[0, :4, 0] = [320, 320, 80, 80]
    fake_yolo[0, 4 + 0, 0] = 0.91  # class 0: chest
    decoded = detector.decode_yolo_output(fake_yolo, (1080, 1920), scale=640 / 1920.0, pad_xy=(0.0, 140.0))
    assert len(decoded) == 1 and decoded[0].label == "chest"
    print(f"[PASS] test_ocr_tpl_and_detector (map_pois={mpois['count']}, yolo_decoded={decoded[0].label})")


def test_keys_angles_and_minigames() -> None:
    assert input_ctl.resolve_key("esc") == ("Escape", "Escape", 27)
    assert input_ctl.resolve_key("f5") == ("F5", "F5", 116)
    assert abs(nav.shortest_angle_delta(350, 10) - 20.0) < 1e-6
    assert abs(nav.shortest_angle_delta(10, 350) - (-20.0)) < 1e-6

    roi = np.zeros((120, 400, 3), dtype=np.uint8)
    roi[40:52, 180:200] = [245, 195, 70]
    bx = minigames.detect_zuzanka_bird_x(roi)
    assert bx is not None and 188.0 <= bx <= 191.0
    print("[PASS] test_keys_angles_and_minigames")


def main() -> int:
    test_responsive_coords()
    test_uid_masked_fixtures()
    test_open_world_and_non_hud()
    test_navmesh_25d()
    test_ocr_tpl_and_detector()
    test_keys_angles_and_minigames()
    print("ALL OFFLINE TESTS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
