"""Offline checks for single-finger MuMu movement and provisional mobile minimap analysis."""

from __future__ import annotations

import contextlib
import importlib
import io
import math
import shlex
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from azp_macos import mumu
from azp_macos.coords import CanvasGeometry


def backend() -> mumu.MumuBackend:
    with patch.object(mumu, "discover_adb", return_value="/fake/adb"):
        result = mumu.MumuBackend(mumu.MumuConfig(address="127.0.0.1:16384"))
    result._serial = "127.0.0.1:16384"
    result._geometry = CanvasGeometry(1280, 720, 0, 0, 1280, 720)
    return result


class MumuTests(unittest.TestCase):
    def test_walk_run_and_diagonal_use_reference_joystick(self):
        device = backend()
        with patch.object(device, "_run", return_value="") as run:
            walk = device.joystick_walk("w", 2.0)
            run_result = device.joystick_walk("w", 2.0, sprint=True)
            device.joystick_walk("wd", 2.0)
        gestures = [shlex.split(call.args[0][-1]) for call in run.call_args_list]
        self.assertEqual(gestures[0], ["input", "swipe", "199", "530", "199", "485", "2000"])
        self.assertEqual(gestures[1], ["input", "swipe", "199", "530", "199", "440", "2000"])
        diagonal = list(map(int, gestures[2][2:6]))
        self.assertAlmostEqual(math.hypot(diagonal[2] - diagonal[0], diagonal[3] - diagonal[1]), 45, delta=1.5)
        self.assertEqual(walk["speed_control"], "joystick_radius")
        self.assertFalse(run_result["sprint_button"])

    def test_unsupported_concurrent_actions_fail_before_touch(self):
        device = backend()
        with patch.object(device, "shell") as shell:
            for flags in ({"jump": True}, {"spam_f": True}):
                with self.assertRaisesRegex(ValueError, "one finger"):
                    device.joystick_walk(**flags)
            self.assertFalse(device.joystick_walk("ws", 1.0)["moved"])
            self.assertFalse(device.joystick_walk("w", 0.0)["moved"])
            with self.assertRaises(ValueError):
                device.joystick_walk("x")
        shell.assert_not_called()

    def test_long_gestures_have_sufficient_adb_timeout(self):
        device = backend()
        with patch.object(device, "_run", return_value="") as run:
            device.joystick_walk("w", 30.0)
        self.assertEqual(run.call_args.kwargs["timeout"], 35.0)

    def test_large_camera_turn_splits_without_truncating_delta(self):
        device = backend()
        with patch.object(device, "swipe") as swipe:
            result = device.turn_camera(2000, -800)
        self.assertEqual(result["swipes"], 4)
        self.assertEqual(swipe.call_count, 4)
        dx = sum(call.args[2] - call.args[0] for call in swipe.call_args_list)
        dy = sum(call.args[3] - call.args[1] for call in swipe.call_args_list)
        self.assertEqual((dx, dy), (2000, -800))
        for call in swipe.call_args_list:
            self.assertTrue(300 <= call.args[2] <= 1840)
            self.assertTrue(120 <= call.args[3] <= 920)
            self.assertEqual(call.kwargs["anchor"], "center")
        with patch.object(device, "swipe") as swipe:
            self.assertEqual(device.turn_camera(0, 0)["swipes"], 0)
        swipe.assert_not_called()

    def test_mobile_minimap_uses_documented_center_and_marks_estimates(self):
        image = Image.new("RGB", (1920, 1080), (40, 70, 45))
        draw = ImageDraw.Draw(image)
        draw.rectangle((246, 146, 254, 154), fill=(245, 245, 245))
        draw.rectangle((195, 172, 200, 178), fill=(235, 200, 70))
        draw.rectangle((201, 174, 207, 176), fill=(235, 200, 70))
        for size in ((1920, 1080), (1280, 720)):
            frame = image.resize(size)
            geom = CanvasGeometry(*size, 0, 0, *size)
            result = mumu.detect_mobile_pois(frame, geom)
            self.assertTrue(result["geometry_estimated"])
            self.assertFalse(result["candidates_verified"])
            self.assertEqual(len(result["pois"]), 1, result)
            poi = result["pois"][0]
            self.assertAlmostEqual(poi["x"], 250 * size[0] / 1920, delta=2)
            self.assertAlmostEqual(poi["y"], 150 * size[1] / 1080, delta=2)
            self.assertTrue(50 <= poi["bearing_deg"] <= 80)
            self.assertFalse(poi["verified"])
            self.assertNotIn("hud", result)

    def test_unreadable_minimap_has_no_fabricated_heading_or_candidates(self):
        geometry = CanvasGeometry(1920, 1080, 0, 0, 1920, 1080)
        for color in ((40, 70, 45), (0, 0, 0), (255, 255, 255)):
            result = mumu.detect_mobile_pois(Image.new("RGB", (1920, 1080), color), geometry)
            self.assertIsNone(result["heading"])
            self.assertEqual(result["pois"], [])

    def test_shared_commands_reach_mumu_from_cli(self):
        cli = importlib.import_module("azp_macos.cli")
        device = Mock()
        device.joystick_walk.return_value = {"ok": True}
        device.turn_camera.return_value = {"ok": True}
        with patch.object(mumu, "backend_from_args", return_value=device), \
                patch.object(mumu.time, "sleep"), contextlib.redirect_stdout(io.StringIO()):
            for command in (
                ["move", "--dir", "wa"], ["walk"], ["run"],
                ["turn", "--dx", "300"], ["dismiss", "--clicks", "3"],
            ):
                self.assertEqual(cli.main(["--backend", "mumu", *command]), 0)
        self.assertEqual(device.joystick_walk.call_count, 3)
        self.assertEqual(device.joystick_walk.call_args.args, ("w", 2.0, True, False, False))
        device.turn_camera.assert_called_once_with(300.0, 0.0, duration=0.224)
        self.assertEqual(device.tap.call_count, 3)
        device.tap.assert_called_with(960, 920, anchor="bc")


if __name__ == "__main__":
    unittest.main()
