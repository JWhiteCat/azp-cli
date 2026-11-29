"""Offline regressions for current upstream perception on the macOS CDP backend."""

from __future__ import annotations

import base64
from io import BytesIO
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from azp_macos import detector, minigames, ocr_tpl, vision, web_win  # noqa: E402
from azp_macos._compat import _NDImageShim  # noqa: E402
from azp_macos.coords import CanvasGeometry  # noqa: E402


def flight_frame(width: int = 1920, height: int = 1080) -> Image.Image:
    image = Image.new("RGB", (width, height), (95, 140, 185))
    draw = ImageDraw.Draw(image)
    geom = vision.geom_from_array(image)
    for box, anchor, color in (
        ((820, 970, 1100, 1035), "bc", (28, 36, 48)),
        ((830, 996, 1090, 1006), "bc", (240, 244, 248)),
        ((1158, 972, 1202, 1025), "bc", (20, 24, 30)),
        ((1166, 980, 1194, 1016), "bc", (235, 240, 245)),
        ((1816, 594, 1860, 616), "mr", (242, 245, 248)),
    ):
        x1, y1, x2, y2 = geom.map_box(*box, anchor=anchor)
        draw.rectangle((x1, y1, x2 - 1, y2 - 1), fill=color)
    return image


class PerceptionTests(unittest.TestCase):
    def test_anomaly_preserves_native_hud_geometry(self) -> None:
        image = flight_frame(1440, 1080)
        result = ocr_tpl.detect_screen_anomaly(image, use_ocr=False)
        self.assertEqual(result["anomaly"], "normal")
        self.assertTrue(result["hud"]["in_world_hud"])
        self.assertTrue(result["hud"]["is_flying"])
        self.assertEqual(result["hud"]["size"], [1440, 1080])

    def test_wide_canvas_world_map_icons(self) -> None:
        image = Image.new("RGB", (1920, 886), (40, 75, 45))
        for name, xy in (("map_star_vein_active", (900, 400)), ("map_bag_shop", (1300, 450))):
            template = Image.open(ROOT / "templates" / (name + ".png")).convert("RGB")
            size = (round(template.width * 886 / 1080), round(template.height * 886 / 1080))
            image.paste(template.resize(size), xy)
        result = ocr_tpl.detect_world_map_pois(image)
        self.assertEqual(result["counts"].get("star_vein_active"), 1, result)
        self.assertEqual(result["counts"].get("shop_bag"), 1, result)

    def test_jpeg_dataset_bootstrap(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "shots"
            source.mkdir()
            Image.new("RGB", (1280, 720), (40, 70, 50)).save(source / "world.jpg")
            Image.new("RGB", (1280, 720), (45, 75, 55)).save(source / "field.jpeg")
            out = Path(temp) / "dataset #1"
            result = detector.init_yolo_dataset(out_dir=str(out), snaps_dir=str(source))
            self.assertEqual(result["train_images"], 2)
            self.assertTrue((out / "images/train/world.jpg").is_file())
            yaml = (out / "data.yaml").read_text()
            self.assertIn('path: "', yaml)
            self.assertIn("dataset #1", yaml)
            guide = (out / "README_TRAIN.md").read_text()
            self.assertIn("python3 azp.py", guide)

    def test_upstream_real_screens_and_masking(self) -> None:
        for name in ("lake_puz2.png", "back_world.png", "kibo_puz3.png"):
            image = Image.open(ROOT / "snaps" / name).convert("RGB")
            hud = vision.analyze_frame(image)
            self.assertTrue(hud["in_world_hud"], (name, hud))
            self.assertFalse(hud["is_flying"])
        self.assertTrue(hud["near_kibo_puzzle"])
        loading = Image.open(ROOT / "snaps/xinya_arrived.png")
        self.assertTrue(vision.analyze_frame(loading)["loading"])
        confirm = Image.open(ROOT / "snaps/home_exit_confirm.png")
        self.assertTrue(vision.analyze_frame(confirm)["confirm_dialog"])
        for name in ("home_ranch.png", "home_ranch_unlock.png", "home_night_grass.png"):
            image = Image.open(ROOT / "snaps" / name)
            self.assertTrue(vision.is_home_ranch(image), name)
            self.assertFalse(vision.analyze_frame(image)["loading"], name)
        for name in ("lake_puz2.png", "back_world.png", "kibo_puz3.png", "xinya_arrived.png",
                     "home_ranch.png", "home_ranch_unlock.png", "home_night_grass.png", "home_exit_confirm.png"):
            path = ROOT / "snaps" / name
            arr = np.asarray(Image.open(path).convert("RGB"))
            height, width = arr.shape[:2]
            box = arr[round(781 / 810 * height):, round(83 / 1440 * width):round(266 / 1440 * width)]
            self.assertLess(float(box.std()), 10.0, path.name)

    def test_responsive_flight_and_damage(self) -> None:
        for size in ((1920, 1080), (1280, 720), (1920, 886)):
            image = flight_frame(*size)
            hud = vision.analyze_frame(image)
            self.assertTrue(hud["in_world_hud"], (size, hud))
            self.assertTrue(hud["is_flying"], (size, hud))
            self.assertFalse(hud["hazard_vignette"])
            geom = vision.geom_from_array(image)
            draw = ImageDraw.Draw(image)
            draw.rectangle(geom.map_box(920, 996, 1020, 1006, anchor="bc"), fill=(215, 50, 55))
            self.assertTrue(vision.analyze_frame(image)["hazard_vignette"])
            draw.rectangle(geom.map_box(720, 92, 1180, 98, anchor="stretch"), fill=(232, 42, 42))
            combat = vision.analyze_frame(image)
            self.assertTrue(combat["in_combat"], (size, combat))
            self.assertFalse(combat["hazard_vignette"])
            self.assertGreaterEqual(combat["enemy_bar_rows"], 4)

    def test_flight_caption_bounds(self) -> None:
        image = flight_frame()
        draw = ImageDraw.Draw(image)
        draw.rectangle((1810, 588, 1868, 622), fill=(95, 140, 185))
        draw.rectangle((1715, 1028, 1885, 1056), fill=(32, 42, 52))
        draw.rectangle((1732, 1038, 1772, 1041), fill=(235, 240, 245))
        draw.rectangle((1828, 1038, 1862, 1041), fill=(235, 240, 245))
        self.assertTrue(vision.analyze_frame(image)["is_flying"])
        draw.rectangle((1718, 1030, 1882, 1054), fill=(235, 240, 238))
        self.assertFalse(vision.analyze_frame(image)["is_flying"])

    def test_interaction_classes_and_responsive_ocr_retry(self) -> None:
        expected = {
            "修复增效设施": "facility", "建造": "facility",
            "元素祭坛": "built_facility", "元素察坛": "built_facility",
            "星辉矿场": "built_facility", "缘岩山地采集小屋": "built_facility",
            "伐木场": "built_facility", "寻觅潜影": "photo_spot", "拍照": "photo_spot",
            "风铜矿": "gather",
        }
        for label, category in expected.items():
            self.assertEqual(ocr_tpl._classify_interact_text(label), category)
        image = Image.new("RGB", (1920, 886), (40, 70, 50))
        geom = vision.geom_from_array(image)
        draw = ImageDraw.Draw(image)
        draw.rectangle(geom.map_box(1145, 548, 1420, 590, anchor="center"), fill=(240, 242, 244))
        ocr = Mock(side_effect=[(None, None), ([([[0, 0], [100, 0], [100, 25], [0, 25]], "元素祭坛", 0.9)], None)])
        with patch.object(ocr_tpl, "get_ocr", return_value=ocr):
            result = ocr_tpl.read_interact_prompt(image)
        self.assertEqual(result["category"], "built_facility")
        self.assertTrue(result["has_interact_f"])
        self.assertEqual([call.args[0].shape[:2] for call in ocr.call_args_list], [(180, 400), (54, 285)])

    def test_keycap_ocr_does_not_hide_interaction_label(self) -> None:
        image = Image.new("RGB", (1920, 1080), (40, 70, 50))
        draw = ImageDraw.Draw(image)
        draw.rectangle((1145, 548, 1420, 590), fill=(240, 242, 244))
        entries = [
            ([[5, 30], [40, 30], [40, 65], [5, 65]], "K", 0.8),
            ([[65, 35], [150, 35], [150, 60], [65, 60]], "修复", 0.9),
        ]
        with patch.object(ocr_tpl, "get_ocr", return_value=Mock(return_value=(entries, None))):
            result = ocr_tpl.read_interact_prompt(image)
        self.assertEqual(result["options"], ["修复"])
        self.assertEqual(result["primary"], "修复")
        self.assertEqual(result["category"], "facility")

    def test_sonar_rejects_sky_and_recovers_soft_core(self) -> None:
        image = np.full((1080, 1920, 3), (38, 62, 118), dtype=np.uint8)
        image[240:270, 520:550] = (92, 140, 205)
        image[250:260, 530:540] = (235, 240, 248)
        image[520:548, 1280:1308] = (28, 155, 232)
        image[529:539, 1289:1299] = (195, 208, 218)
        detections = detector.detect_cabbage_seeds_cv(image)
        self.assertEqual(len(detections), 1)
        self.assertAlmostEqual(detections[0].cx, 1294, delta=12)

    def test_race_roi_offset(self) -> None:
        image = np.full((650, 1760, 3), (30, 50, 40), dtype=np.uint8)
        image[256:284, 1106:1134] = (35, 165, 245)
        image[264:276, 1114:1126] = (245, 248, 252)
        waypoint = minigames.find_race_waypoint(image)
        self.assertIsNotNone(waypoint)
        self.assertAlmostEqual(waypoint[0], 1200, delta=12)
        self.assertAlmostEqual(waypoint[1], 400, delta=12)

    def test_cabbage_model_miss_uses_cv(self) -> None:
        model = Mock()
        model.detect_rgb.return_value = ([], {})
        image = np.zeros((740, 1640, 3), dtype=np.uint8)
        image[280:304, 1180:1196] = (205, 248, 70)
        grabber = Mock()
        grabber.grab.return_value = image
        geom = CanvasGeometry(1920, 1080, 0, 0, 1920, 1080)
        with patch.object(detector, "YoloOnnxDetector", return_value=model), \
                patch.object(minigames, "get_canvas_geometry", return_value=geom), \
                patch.object(minigames, "FastWebROIGrabber", return_value=grabber), \
                patch.object(minigames, "input_ctl"), \
                patch.object(minigames.time, "sleep"), \
                patch.object(minigames.time, "time", side_effect=[0.0, 0.1, 0.1, 2.0, 2.0]):
            result = minigames.solve_cabbage(Mock(), max_sec=1.0, model_path="custom.onnx")
        self.assertEqual(result["seen_frames"], 1)

    def test_exact_edt_without_scipy(self) -> None:
        mask = np.ones((4, 5), dtype=bool)
        mask[1, 2] = False
        yy, xx = np.indices(mask.shape)
        np.testing.assert_allclose(_NDImageShim.distance_transform_edt(mask), np.hypot(yy - 1, xx - 2), atol=1e-6)
        np.testing.assert_allclose(_NDImageShim.distance_transform_edt(np.ones((3, 4))), np.hypot(yy[:3, :4] + 1, xx[:3, :4]))
        np.testing.assert_array_equal(_NDImageShim.distance_transform_edt(np.zeros((2, 2))), 0)

    def test_morphology_zero_background_border(self) -> None:
        expected = np.zeros((3, 3), dtype=bool)
        expected[1, 1] = True
        np.testing.assert_array_equal(_NDImageShim.binary_erosion(np.ones((3, 3))), expected)

    def test_capture_roi_zero_size_raises_and_checks_guards(self) -> None:
        for eval_result in (None, {"w": 0, "h": 1080, "rx": 0, "ry": 0, "rw": 0, "rh": 0, "data": None}):
            with self.subTest(eval_result=eval_result):
                client = Mock()
                client.eval.return_value = eval_result
                with self.assertRaises(RuntimeError):
                    web_win.capture_roi_np(client, 100, 100, 300, 220)
                client.cdp.assert_not_called()
                js = client.eval.call_args.args[0]
                self.assertIn("!sourceW || !sourceH", js)
                self.assertIn('getContext("2d")', js)
                self.assertIn("SecurityError", js)

    def test_capture_roi_security_error_falls_back_to_cdp_crop(self) -> None:
        # Full canvas screenshot at 1280x720 representing a 1920x1080 native canvas
        shot_img = Image.new("RGB", (1280, 720), (20, 30, 40))
        draw = ImageDraw.Draw(shot_img)
        # Paint a red marker inside native ROI (480, 270, 960, 540) => 1280x720 rect (320, 180, 640, 360)
        draw.rectangle((320, 180, 639, 359), fill=(220, 40, 50))
        buf = BytesIO()
        shot_img.save(buf, format="JPEG", quality=95)

        client = Mock()
        client.eval.return_value = {
            "w": 1920, "h": 1080, "rx": 10, "ry": 20, "rw": 1280, "rh": 720,
            "dpr": 2, "data": None,
        }
        client.cdp.return_value = {"data": base64.b64encode(buf.getvalue()).decode("ascii")}

        roi = web_win.capture_roi_np(client, 480, 270, 960, 540, quality=0.8)
        self.assertEqual(roi.shape, (270, 480, 3))
        self.assertGreater(float(roi[100:170, 150:330, 0].mean()), 200.0)
        self.assertLess(float(roi[100:170, 150:330, 1].mean()), 60.0)
        method, params = client.cdp.call_args.args
        self.assertEqual(method, "Page.captureScreenshot")
        self.assertEqual(params["clip"], {"x": 10, "y": 20, "width": 1280, "height": 720, "scale": 1})
        self.assertEqual(params["quality"], 80)

    def test_hybrid_detector_and_prelabel_preserve_non_16_9_template_scaling(self) -> None:
        image = Image.new("RGB", (1920, 886), (40, 75, 45))
        template = Image.open(ROOT / "templates" / "hud_chest.png").convert("RGB")
        ui_scale = 886.0 / 1080.0
        scaled_size = (round(template.width * ui_scale), round(template.height * ui_scale))
        paste_xy = (900, 400)
        image.paste(template.resize(scaled_size), paste_xy)

        seen_shapes: list[tuple[int, int]] = []
        real_match = ocr_tpl.match_template

        def spy_match(img, *args, **kwargs):
            arr = vision.to_rgb_array(Image.open(img).convert("RGB") if isinstance(img, str) else img)
            seen_shapes.append(arr.shape[:2])
            return real_match(img, *args, **kwargs)

        det = detector.HybridDetector(model_path=None, conf_thres=0.74)
        with patch.object(ocr_tpl, "match_template", side_effect=spy_match):
            res = det.detect(image, classes=("chest",), use_ocr=False)

        self.assertEqual(seen_shapes, [(886, 1920)])
        self.assertEqual(res["count"], 1, res)
        box = res["detections"][0]
        expected_cx = paste_xy[0] + scaled_size[0] * 0.5
        expected_cy_1080 = (paste_xy[1] + scaled_size[1] * 0.5) * (1080.0 / 886.0)
        self.assertAlmostEqual(box["cx"], expected_cx, delta=4.0)
        self.assertAlmostEqual(box["cy"], expected_cy_1080, delta=4.0)

        with tempfile.TemporaryDirectory() as temp:
            train_img_dir = Path(temp) / "images" / "train"
            train_img_dir.mkdir(parents=True)
            image.save(train_img_dir / "wide.png")
            prelabel_shapes: list[tuple[int, int]] = []

            def spy_prelabel(img, *args, **kwargs):
                arr = vision.to_rgb_array(Image.open(img).convert("RGB") if isinstance(img, str) else img)
                prelabel_shapes.append(arr.shape[:2])
                return real_match(img, *args, **kwargs)

            with patch.object(ocr_tpl, "match_template", side_effect=spy_prelabel):
                summary = detector.prelabel_yolo_dataset(
                    dataset_dir=temp, min_score=0.74, classes=("chest",),
                )
            self.assertEqual(prelabel_shapes, [(886, 1920)])
            self.assertEqual(summary["total_boxes"], 1, summary)
            label_line = (Path(temp) / "labels" / "train" / "wide.txt").read_text(encoding="utf-8").strip()
            cls_id, cx_n, cy_n, _, _ = [float(tok) for tok in label_line.split()]
            self.assertEqual(int(cls_id), 0)
            self.assertAlmostEqual(cx_n, expected_cx / 1920.0, delta=0.01)
            self.assertAlmostEqual(cy_n, (paste_xy[1] + scaled_size[1] * 0.5) / 886.0, delta=0.01)


if __name__ == "__main__":
    unittest.main()
