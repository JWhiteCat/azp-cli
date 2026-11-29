"""Offline regressions for responsive web navigation and cancellation boundaries."""
from __future__ import annotations

import math
from pathlib import Path
import sys
import unittest
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from azp_macos import actions, nav, vision


class NavigationTests(unittest.TestCase):
    def test_player_arrow_heading_at_multiple_canvas_sizes(self) -> None:
        for size in ((1920, 1080), (1280, 720), (1920, 886)):
            for bearing in (0, 90, 180, 270):
                frame = Image.new("RGB", size, (30, 60, 30))
                geom = vision.geom_from_array(frame)
                radians = math.radians(bearing)
                vertices = []
                for dx, dy in ((0, -9), (7, 9), (0, 5), (-7, 9)):
                    rx = dx * math.cos(radians) - dy * math.sin(radians)
                    ry = dx * math.sin(radians) + dy * math.cos(radians)
                    vertices.append(geom.map_point(nav.MM_CX + rx, nav.MM_CY + ry, anchor="tl"))
                ImageDraw.Draw(frame).polygon(vertices, fill=(245, 205, 85))
                heading = nav.estimate_player_heading(np.asarray(frame), geom)
                self.assertIsNotNone(heading, (size, bearing))
                self.assertLess(abs(nav.shortest_angle_delta(bearing, heading)), 20.0, (size, bearing, heading))

    def test_softened_low_resolution_minimap_poi(self) -> None:
        image = Image.new("RGB", (1920, 1080), (35, 65, 35))
        ImageDraw.Draw(image).rectangle((179, 92, 189, 102), fill=(205, 205, 205))
        frame = np.asarray(image.resize((1280, 720), Image.Resampling.BILINEAR))
        pois = nav.detect_minimap_pois(frame)
        self.assertEqual(len(pois), 1, pois)
        self.assertAlmostEqual(pois[0]["dist_px"], math.hypot(184 - nav.MM_CX, 97 - nav.MM_CY), delta=3.0)
        self.assertFalse(pois[0]["completed"])

    def test_turn_only_bearing_preserves_zero_movement(self) -> None:
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        geom = vision.geom_from_array(frame)
        with (
            mock.patch.object(nav, "capture_canvas_np", return_value=(frame, geom)),
            mock.patch.object(nav, "analyze_frame", return_value={"in_world_hud": True}),
            mock.patch.object(nav, "detect_heading", return_value={"heading_deg": 0.0, "confidence": 0.8}),
            mock.patch.object(nav, "detect_minimap_pois", return_value=[]),
            mock.patch.object(nav.input_ctl, "turn") as turn,
            mock.patch.object(nav.input_ctl, "key_down") as key_down,
            mock.patch.object(nav.time, "sleep"),
        ):
            result = nav.goto_bearing(object(), 90.0, sec=0.0)
        self.assertEqual(result["moved_sec"], 0.0)
        self.assertTrue(turn.called)
        key_down.assert_not_called()

    def test_movement_releases_pressed_keys_on_failure(self) -> None:
        client = object()
        with (
            mock.patch.object(actions.input_ctl, "key_down", side_effect=[None, RuntimeError("lost connection")]),
            mock.patch.object(actions.input_ctl, "key_up") as key_up,
        ):
            with self.assertRaisesRegex(RuntimeError, "lost connection"):
                actions.move(client, direction="wa", sec=1.0)
        key_up.assert_called_once_with(client, "w")

    def test_hold_releases_all_keys_on_takeover(self) -> None:
        client = object()
        with (
            mock.patch.object(nav.input_ctl, "key_down"),
            mock.patch.object(nav.input_ctl, "key_up") as key_up,
        ):
            completed = nav._hold_keys(client, ["w", "space"], 1.0, mock.Mock(side_effect=[False, True]))
        self.assertFalse(completed)
        self.assertEqual(key_up.call_args_list, [mock.call(client, "space"), mock.call(client, "w")])

    def test_landing_timeout_keeps_mount(self) -> None:
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        geom = vision.geom_from_array(frame)
        with (
            mock.patch.object(nav, "capture_canvas_np", return_value=(frame, geom)),
            mock.patch.object(nav, "analyze_frame", return_value={"is_flying": True}),
            mock.patch.object(nav.input_ctl, "press_key") as press_key,
        ):
            result = nav.safe_land(object(), max_sec=0.0)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "touchdown_timeout")
        press_key.assert_not_called()

    def test_failed_takeoff_does_not_cruise(self) -> None:
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        with (
            mock.patch.object(nav, "capture_canvas_np", return_value=(frame, vision.geom_from_array(frame))),
            mock.patch.object(nav, "analyze_frame", return_value={"is_flying": False}),
            mock.patch.object(actions, "mount") as mount,
            mock.patch.object(nav, "_hold_keys", return_value=True),
            mock.patch.object(nav, "approach_poi") as approach,
        ):
            result = nav.fly_to_bearing(object(), 90.0)
        self.assertEqual(result["error"], "takeoff_failed")
        self.assertEqual(mount.call_count, 2)
        approach.assert_not_called()

    def test_verified_flight_runs_requested_landing(self) -> None:
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        hud = {"is_flying": True, "in_world_hud": True, "hp_bar_ratio": 0.7, "in_combat": False}
        with (
            mock.patch.object(nav, "capture_canvas_np", return_value=(frame, vision.geom_from_array(frame))),
            mock.patch.object(nav, "analyze_frame", return_value=hud),
            mock.patch.object(nav, "approach_poi", return_value={"aborted": False}),
            mock.patch.object(nav, "_hold_keys", return_value=True),
            mock.patch.object(nav.vision, "minimap_diff", return_value=10.0),
            mock.patch.object(nav, "detect_minimap_pois", return_value=[]),
            mock.patch.object(nav, "safe_land", return_value={"ok": True}) as land,
            mock.patch.object(actions, "mount") as mount,
        ):
            client = object()
            result = nav.fly_to_bearing(client, 90.0, fly_sec=0.2, climb_sec=0.0, land=True)
        self.assertTrue(result["ok"])
        land.assert_called_once_with(client, dismount=True, abort_fn=None)
        mount.assert_not_called()

    def test_settled_landing_dismounts(self) -> None:
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        with (
            mock.patch.object(nav, "capture_canvas_np", return_value=(frame, vision.geom_from_array(frame))),
            mock.patch.object(nav, "analyze_frame", side_effect=[{"is_flying": True}] * 3 + [{"is_flying": False}]),
            mock.patch.object(nav, "_hold_keys", return_value=True),
            mock.patch.object(nav.vision, "frame_diff", return_value=0.0),
            mock.patch.object(nav.time, "sleep"),
            mock.patch.object(nav.input_ctl, "press_key") as press_key,
        ):
            client = object()
            result = nav.safe_land(client)
        self.assertTrue(result["ok"])
        self.assertTrue(result["dismounted"])
        press_key.assert_called_once_with(client, "t", hold=0.06)

    def test_hunt_reports_missing_ocr_before_interaction(self) -> None:
        from azp_macos import ocr_tpl
        hud = {"in_world_hud": True, "loading": False, "in_combat": False, "near_kibo_puzzle": False, "has_interact_f": True}
        frame = Image.new("RGB", (1920, 1080), (40, 70, 40))
        with (
            mock.patch.object(nav, "capture_canvas_pil", return_value=(frame, None)),
            mock.patch.object(nav, "analyze_frame", return_value=hud),
            mock.patch.object(ocr_tpl, "is_ocr_available", return_value=False),
            mock.patch.object(nav.input_ctl, "key_up"),
            mock.patch.object(actions, "build_facility") as build,
            mock.patch.object(actions, "interact") as interact,
        ):
            result = nav.hunt_pois(object(), steps=1)
        self.assertEqual(result["stop_reason"], "ocr_required_for_interaction")
        build.assert_not_called()
        interact.assert_not_called()

    def test_hunt_escalates_stalled_poi_to_landed_flight(self) -> None:
        hud = {"in_world_hud": True, "loading": False, "in_combat": False, "near_kibo_puzzle": False, "has_interact_f": False}
        frame = Image.new("RGB", (1920, 1080), (40, 70, 40))
        poi = {"completed": False, "dist_px": 50.0, "bearing_deg": 90.0}
        with (
            mock.patch.object(nav, "capture_canvas_pil", return_value=(frame, None)),
            mock.patch.object(nav, "analyze_frame", return_value=hud),
            mock.patch.object(nav, "detect_minimap_pois", side_effect=[[poi], [{**poi, "dist_px": 49.0}], []]),
            mock.patch.object(nav, "approach_poi", return_value={"aborted": False, "unstuck_count": 0}),
            mock.patch.object(nav, "fly_to_bearing", return_value={"ok": True}) as fly,
            mock.patch.object(nav.input_ctl, "key_up"),
        ):
            result = nav.hunt_pois(object(), steps=3)
        self.assertTrue(result["ok"])
        self.assertEqual(result["stop_reason"], "no_more_pois")
        self.assertEqual(result["stats"]["flight_climbs"], 1)
        self.assertTrue(fly.call_args.kwargs["land"])

    def test_coop_waits_before_home_exit(self) -> None:
        with (
            mock.patch.object(actions, "install_user_activity_tracker"),
            mock.patch.object(actions, "get_user_idle_sec", return_value=0.0),
            mock.patch.object(actions, "capture_canvas_np") as capture,
            mock.patch.object(actions, "exit_home_ranch") as exit_home,
        ):
            result = actions.coop_explore(object(), idle_sec=15.0, max_wait=0.0)
        self.assertEqual(result["stop_reason"], "user_active_timeout")
        capture.assert_not_called()
        exit_home.assert_not_called()

    def test_background_explore_checks_focus_before_input(self) -> None:
        client = mock.Mock()
        client.eval.return_value = True
        with (
            mock.patch.object(actions, "is_game_foreground", return_value=True),
            mock.patch.object(actions, "capture_canvas_np") as capture,
        ):
            result = actions.explore(client, require_unfocused=True)
        self.assertEqual(result["steps"], 0)
        self.assertTrue(result["aborted"])
        capture.assert_not_called()

    def test_failed_nav_flight_keeps_measured_position_and_memory(self) -> None:
        from azp_macos import navmesh
        import tempfile

        cases = (
            ({"ok": False, "error": "takeoff_failed"}, "takeoff_failed"),
            ({"ok": False, "aborted_hazard": True}, "hazard_vignette"),
            ({"ok": False, "aborted": True}, "user_takeover"),
            ({"ok": False, "stop_reason": "flight_failed"}, "flight_failed"),
        )
        for action_result, reason in cases:
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as cache:
                cmap = navmesh.CostMap25D(
                    "failed_flight", 100, 100, 10,
                    np.full((10, 10), 2.1, dtype=np.float32),
                    np.full((10, 10), navmesh.TERRAIN_GRASS, dtype=np.uint8),
                    np.zeros((10, 10), dtype=np.float32),
                )
                plan = {"ok": True, "segments": [{"bearing_deg": 90.0, "dist_px": 40.0}]}
                with (
                    mock.patch.object(cmap, "find_path", return_value=plan),
                    mock.patch.object(cmap, "localize_minimap") as localize,
                    mock.patch.object(navmesh, "capture_canvas_pil") as capture,
                    mock.patch.object(nav, "fly_to_bearing", return_value=action_result) as fly,
                    mock.patch.object(nav, "safe_land") as land,
                    mock.patch.object(actions, "mount") as mount,
                ):
                    result = navmesh.navigate_with_costmap(
                        cmap, (90, 50), start_xy=(10, 50), mode="fly", max_legs=3,
                        arrive_px=5.0, cache_dir=cache, client=object(),
                    )
                self.assertFalse(result["ok"])
                self.assertEqual(result["stop_reason"], reason)
                self.assertEqual(result["final_xy"], [10, 50])
                self.assertEqual(result["actual_track"], [[10, 50]])
                self.assertEqual(cmap.memory.trails, [])
                self.assertEqual(cmap.memory.obstacles, [])
                fly.assert_called_once()
                capture.assert_not_called()
                localize.assert_not_called()
                land.assert_not_called()
                mount.assert_not_called()

    def test_hunt_timeout_and_takeover_send_no_key_releases(self) -> None:
        for timeout in (True, False):
            with (
                self.subTest(timeout=timeout),
                mock.patch.object(nav, "install_user_activity_tracker"),
                mock.patch.object(nav, "get_user_idle_sec", side_effect=[0.0] if timeout else [99.0, 0.0]),
                mock.patch.object(nav.time, "time", side_effect=[0.0, 100.0]),
                mock.patch.object(nav, "capture_canvas_pil") as capture,
                mock.patch.object(nav.input_ctl, "key_up") as key_up,
                mock.patch.object(nav.input_ctl, "key_down") as key_down,
            ):
                result = nav.hunt_pois(object(), idle_sec=15.0)
            self.assertEqual(result["stop_reason"], "user_active_timeout" if timeout else "user_takeover")
            capture.assert_not_called()
            key_up.assert_not_called()
            key_down.assert_not_called()

    def test_hunt_stops_failed_combat_before_counters_and_loot(self) -> None:
        frame = Image.new("RGB", (1920, 1080), (40, 70, 40))
        hud = {"in_world_hud": True, "loading": False, "in_combat": True}
        cases = (
            ({"ok": False, "aborted": True}, "user_takeover"),
            ({"ok": False, "aborted_hazard": True}, "hazard_vignette"),
            ({"ok": False, "stop_reason": "combat_incomplete"}, "combat_incomplete"),
        )
        for action_result, reason in cases:
            with (
                self.subTest(reason=reason),
                mock.patch.object(nav, "capture_canvas_pil", return_value=(frame, None)) as capture,
                mock.patch.object(nav, "analyze_frame", return_value=hud),
                mock.patch.object(actions, "combat", return_value=action_result) as combat,
                mock.patch.object(actions, "interact") as interact,
                mock.patch.object(actions, "dismiss") as dismiss,
                mock.patch.object(nav.input_ctl, "key_up") as key_up,
            ):
                result = nav.hunt_pois(object(), steps=3)
            self.assertEqual(result["stop_reason"], reason)
            self.assertEqual(result["stats"]["combats_won"], 0)
            self.assertEqual(result["steps_run"], 1)
            combat.assert_called_once()
            capture.assert_called_once()
            interact.assert_not_called()
            dismiss.assert_not_called()
            key_up.assert_not_called()

    def test_hunt_stops_failed_flight_without_counting_climb(self) -> None:
        hud = {"in_world_hud": True, "loading": False, "in_combat": False, "near_kibo_puzzle": False, "has_interact_f": False}
        frame = Image.new("RGB", (1920, 1080), (40, 70, 40))
        poi = {"completed": False, "dist_px": 50.0, "bearing_deg": 90.0}
        cases = (
            ({"ok": False, "error": "takeoff_failed"}, "takeoff_failed"),
            ({"ok": False, "aborted_hazard": True}, "hazard_vignette"),
            ({"ok": False, "aborted": True}, "user_takeover"),
        )
        for action_result, reason in cases:
            with (
                self.subTest(reason=reason),
                mock.patch.object(nav, "capture_canvas_pil", return_value=(frame, None)),
                mock.patch.object(nav, "analyze_frame", return_value=hud),
                mock.patch.object(nav, "detect_minimap_pois", side_effect=[[poi], [{**poi, "dist_px": 49.0}]]),
                mock.patch.object(nav, "approach_poi", return_value={"aborted": False}) as approach,
                mock.patch.object(nav, "fly_to_bearing", return_value=action_result) as fly,
                mock.patch.object(nav.input_ctl, "key_up") as key_up,
            ):
                result = nav.hunt_pois(object(), steps=3)
            self.assertEqual(result["stop_reason"], reason)
            self.assertEqual(result["stats"]["flight_climbs"], 0)
            self.assertEqual(result["steps_run"], 2)
            self.assertEqual(approach.call_count, 2)
            fly.assert_called_once()
            key_up.assert_not_called()

    def test_coop_takeover_stops_without_blanket_cleanup(self) -> None:
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        hud = {"in_world_hud": True, "loading": False, "in_combat": False, "near_kibo_puzzle": False}
        with (
            mock.patch.object(actions, "install_user_activity_tracker"),
            mock.patch.object(actions, "get_user_idle_sec", return_value=99.0),
            mock.patch.object(actions, "capture_canvas_np", return_value=(frame, vision.geom_from_array(frame))),
            mock.patch.object(actions, "analyze_frame", return_value=hud),
            mock.patch.object(nav, "detect_minimap_pois", return_value=[]),
            mock.patch.object(actions, "move", return_value={"aborted": True}) as move,
            mock.patch.object(actions.input_ctl, "key_up") as key_up,
        ):
            result = actions.coop_explore(object(), steps=3, auto_exit_home=False)
        self.assertEqual(result["stop_reason"], "user_takeover")
        self.assertEqual(result["completed_steps"], 0)
        move.assert_called_once()
        key_up.assert_not_called()

    def test_incomplete_combat_skips_loot(self) -> None:
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        hud = {"in_world_hud": True, "in_combat": True}
        with (
            mock.patch.object(actions.time, "monotonic", side_effect=[0.0, 2.0, 2.0]),
            mock.patch.object(actions, "capture_canvas_np", return_value=(frame, vision.geom_from_array(frame))),
            mock.patch.object(actions, "analyze_frame", return_value=hud),
            mock.patch.object(actions, "interact") as interact,
        ):
            result = actions.combat(object(), sec=1.0, summon_kibo=False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["stop_reason"], "combat_incomplete")
        interact.assert_not_called()

    def test_recovery_stops_before_next_input_after_takeover(self) -> None:
        from azp_macos import ocr_tpl
        frame = Image.new("RGB", (1920, 1080))
        with (
            mock.patch.object(ocr_tpl, "capture_canvas_pil", return_value=(frame, None)),
            mock.patch.object(ocr_tpl, "detect_screen_anomaly", return_value={"anomaly": "build_panel", "action": "build"}),
            mock.patch.object(ocr_tpl, "is_ocr_available", return_value=False),
            mock.patch.object(ocr_tpl.time, "sleep"),
            mock.patch.object(ocr_tpl.ctl, "click") as click,
        ):
            result = ocr_tpl.recover_anomaly(object(), auto_confirm_repair=True, abort_fn=mock.Mock(side_effect=[False, True]))
        self.assertEqual(result["stop_reason"], "user_takeover")
        self.assertEqual(result["executed"], "clicked_build")
        click.assert_called_once()


if __name__ == "__main__":
    unittest.main()
