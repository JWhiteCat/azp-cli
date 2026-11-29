"""Battle-to-chest regressions without live game input or reward claims."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest import mock

import cv2
import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from azp_macos import crystal_battle, vision
from azp_macos.crystal_ui import Screen


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class CrystalBattleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = Clock()
        self.image = Image.new("RGB", (1200, 550), (30, 65, 30))
        self.geom = vision.geom_from_array(self.image)
        self.patches = [
            mock.patch.object(crystal_battle.time, "monotonic", self.clock.monotonic),
            mock.patch.object(crystal_battle.time, "sleep", self.clock.sleep),
            mock.patch.object(crystal_battle.input_ctl, "press_key"),
            mock.patch.object(crystal_battle.input_ctl, "click"),
            mock.patch.object(crystal_battle.input_ctl, "turn"),
            mock.patch.object(crystal_battle.actions, "move", return_value={"completed": True}),
        ]
        started = [patch.start() for patch in self.patches]
        self.press_key, self.click, self.turn, self.move = started[2:]
        for patch in self.patches:
            self.addCleanup(patch.stop)

    def screen(self, kind: str = "battle", objective: str = "击败敌人波次0/2", **kwargs) -> Screen:
        return Screen(kind, self.geom, image=self.image, objective=objective, **kwargs)

    def test_initial_chest_dialog_returns_without_any_input(self) -> None:
        with mock.patch.object(crystal_battle, "observe", return_value=self.screen("chest")):
            self.assertIsNone(crystal_battle.play_battle(object()))
        self.press_key.assert_not_called()
        self.click.assert_not_called()
        self.move.assert_not_called()

    def test_auto_battle_is_enabled_once_and_stops_before_claiming(self) -> None:
        screens = [
            self.screen(objective="前往调查0/1", auto_available=True),
            self.screen(auto_enabled=True, auto_available=True),
            self.screen(objective="打开宝箱，领取任务奖励", auto_enabled=True, challenge_complete=True),
            self.screen("chest"),
        ]
        with mock.patch.object(crystal_battle, "observe", side_effect=screens):
            crystal_battle.play_battle(object())
        self.press_key.assert_called_once_with(mock.ANY, "f1")
        self.click.assert_not_called()
        self.move.assert_not_called()

    def test_first_clear_moves_fights_and_only_opens_the_chest(self) -> None:
        screens = [
            self.screen(objective="前往调查0/1"),
            self.screen(challenge_started=True),
            self.screen(objective="打开宝箱，领取任务奖励", challenge_complete=True),
            self.screen("chest"),
        ]
        with (
            mock.patch.object(crystal_battle, "observe", side_effect=screens),
            mock.patch.object(crystal_battle, "find_chest_marker", return_value=(600, 170)),
        ):
            crystal_battle.play_battle(object())
        self.assertEqual(self.click.call_count, 4)
        self.assertEqual([call.args[1] for call in self.press_key.call_args_list], ["e", "shift"])
        self.assertEqual(self.move.call_count, 2)
        self.assertFalse(self.move.call_args_list[0].kwargs.get("spam_f", False))
        self.assertTrue(self.move.call_args_list[1].kwargs["spam_f"])

    def test_unexpected_menu_receives_no_inputs(self) -> None:
        with mock.patch.object(crystal_battle, "observe", return_value=self.screen("prepare")):
            with self.assertRaisesRegex(RuntimeError, "left the battle unexpectedly"):
                crystal_battle.play_battle(object())
        self.press_key.assert_not_called()
        self.click.assert_not_called()
        self.move.assert_not_called()

    def test_ocr_loss_waits_and_stops_without_inputs(self) -> None:
        with mock.patch.object(crystal_battle, "observe", return_value=self.screen(objective="挑战目标")):
            with self.assertRaisesRegex(RuntimeError, "objective could not be read"):
                crystal_battle.play_battle(object())
        self.click.assert_not_called()
        self.press_key.assert_not_called()

    def test_auto_start_failure_does_not_toggle_repeatedly(self) -> None:
        with mock.patch.object(crystal_battle, "observe", return_value=self.screen(auto_available=True)):
            with self.assertRaisesRegex(RuntimeError, "did not start after F1"):
                crystal_battle.play_battle(object())
        self.press_key.assert_called_once_with(mock.ANY, "f1")
        self.click.assert_not_called()

    def test_cancel_mid_manual_rotation_stops_remaining_inputs(self) -> None:
        abort = mock.Mock(side_effect=[False, False, True])
        with mock.patch.object(crystal_battle, "observe", return_value=self.screen(challenge_started=True)):
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                crystal_battle.play_battle(object(), abort_fn=abort)
        self.assertEqual(self.click.call_count, 1)
        self.press_key.assert_not_called()

    def test_loading_timeout_has_no_input(self) -> None:
        with mock.patch.object(crystal_battle, "observe", return_value=self.screen("loading")):
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                crystal_battle.play_battle(object(), timeout=2)
        self.click.assert_not_called()
        self.press_key.assert_not_called()

    def test_failed_battle_has_no_input(self) -> None:
        with mock.patch.object(crystal_battle, "observe", return_value=self.screen(objective="挑战失败")):
            with self.assertRaisesRegex(RuntimeError, "commission failed"):
                crystal_battle.play_battle(object())
        self.click.assert_not_called()
        self.press_key.assert_not_called()

    def test_offscreen_chest_rotates_without_blind_movement(self) -> None:
        screens = [self.screen(objective="打开宝箱", challenge_complete=True), self.screen("chest")]
        with (
            mock.patch.object(crystal_battle, "observe", side_effect=screens),
            mock.patch.object(crystal_battle, "find_chest_marker", return_value=(510, 450)),
        ):
            crystal_battle.play_battle(object())
        self.turn.assert_called_once_with(mock.ANY, 900)
        self.move.assert_not_called()

    def test_missing_chest_marker_stops_after_full_search(self) -> None:
        screen = self.screen(objective="打开宝箱", challenge_complete=True)
        with (
            mock.patch.object(crystal_battle, "observe", return_value=screen),
            mock.patch.object(crystal_battle, "find_chest_marker", return_value=None),
        ):
            with self.assertRaisesRegex(RuntimeError, "waypoint could not be located"):
                crystal_battle.play_battle(object())
        self.assertEqual(self.turn.call_count, 6)
        self.move.assert_not_called()

    def test_chest_marker_is_scaled_for_wide_and_16_by_9_canvases(self) -> None:
        template = cv2.imread(str(crystal_battle.CHEST_TEMPLATE))
        template = cv2.cvtColor(template, cv2.COLOR_BGR2RGB)
        for size in ((1200, 550), (1280, 720), (1920, 1080), (1920, 880)):
            frame = Image.new("RGB", size, (35, 70, 35))
            geom = vision.geom_from_array(frame)
            scale = geom.ui_scale / crystal_battle._TEMPLATE_UI_SCALE
            patch = cv2.resize(template, (round(template.shape[1] * scale), round(template.shape[0] * scale)))
            x, y = round(size[0] * 0.7), round(size[1] * 0.4)
            frame.paste(Image.fromarray(patch), (x, y))
            point = crystal_battle.find_chest_marker(frame, geom)
            self.assertIsNotNone(point, size)
            self.assertAlmostEqual(point[0], x + patch.shape[1] / 2, delta=2)
            self.assertAlmostEqual(point[1], y + patch.shape[0] / 2, delta=2)

    def test_chest_marker_rejects_blank_scene(self) -> None:
        self.assertIsNone(crystal_battle.find_chest_marker(self.image, self.geom))


if __name__ == "__main__":
    unittest.main()
