"""Offline controller regressions for the complete spending loop and ambiguous rewards."""
from __future__ import annotations

from dataclasses import replace
from contextlib import redirect_stdout
import importlib
from io import StringIO
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from azp_macos import crystals
from azp_macos.coords import CanvasGeometry
from azp_macos.crystal_ui import Screen

G = CanvasGeometry(1920, 880, 0, 0, 1728, 793)
POINTS = {name: (100 + i * 30, 200) for i, name in enumerate(
    ("日常委托", "结晶萃取", "单人挑战", "开始委托", "领取结算", "返回", "倍率", "1倍", "2倍", "3倍", "难度1", "难度2")
)}


class Menu(Screen):
    unlocked = 1

    def point(self, label):
        return POINTS.get(label)

    def tier_point(self, level):
        return POINTS[f"难度{level}"] if level <= self.unlocked else None

    def multiplier_option(self, n):
        return POINTS.get(f"{n}倍") if self.dropdown_open else None

    def control(self, name):
        return POINTS["倍率"] if name == "multiplier" else None


def daily(stamina, level=1, unlocked=1, selected=True):
    screen = Menu("daily", G, crystal=selected, difficulty=level, stamina=stamina, cost=30)
    screen.unlocked = unlocked
    return screen


def round_frames(menu, difficulty, count, after, previous_multiplier=1):
    chosen = daily(menu.stamina, menu.difficulty, menu.unlocked)
    frames = [chosen]
    if chosen.difficulty != difficulty:
        frames.append(daily(menu.stamina, difficulty, difficulty))
    frames.extend([Menu("prepare", G, crystal=True, difficulty=difficulty, stamina=menu.stamina, cost=30),
                   Menu("battle", G)])
    chest = Menu("chest", G, stamina=menu.stamina, multiplier=previous_multiplier, cost=30 * previous_multiplier)
    frames.append(chest)
    if count != previous_multiplier:
        frames.append(replace(chest, dropdown_open=True))
    frames.extend([replace(chest, multiplier=count, cost=30 * count), Menu("results", G, crystal=True), after])
    return frames


class CrystalRunTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.click = self.enter_patch(crystals.input_ctl, "click")
        self.key = self.enter_patch(crystals.input_ctl, "press_key")
        self.battle = self.enter_patch(crystals, "play_battle")
        self.observe = self.enter_patch(crystals.crystal_ui, "observe")
        self.enter_patch(crystals.time, "sleep")
        clock = self.enter_patch(crystals.time, "monotonic")
        clock.side_effect = iter(range(10000))
        self.run_state = crystals.CrystalRun(self.client)

    def enter_patch(self, owner, attribute):
        ctx = patch.object(owner, attribute)
        result = ctx.start()
        self.addCleanup(ctx.stop)
        return result

    def run_frames(self, frames):
        self.observe.side_effect = frames
        return self.run_state.run()

    def clicks(self, text):
        return sum(call.args[1:3] == POINTS[text] for call in self.click.call_args_list)

    def test_first_clear_then_repeated_tier_two_with_natural_recovery(self):
        initial = daily(300, selected=False)
        menus = [initial, daily(270, 1, 2), daily(180, 2, 2), daily(91, 2, 2), daily(1, 2, 2)]
        frames = [Menu("world", G), Menu("hub", G), initial]
        for i, (difficulty, count, previous) in enumerate([(1, 1, 1), (2, 3, 1), (2, 3, 3), (2, 3, 3)]):
            frames.extend(round_frames(menus[i], difficulty, count, menus[i + 1], previous))
        frames.extend([Menu("hub", G), Menu("world", G)])
        result = self.run_frames(frames)
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["stamina_before"], result["stamina_spent"], result["stamina_after"]), (300, 300, 1))
        self.assertEqual([e["cost"] for e in result["settlements"]], [30, 90, 90, 90])
        self.assertEqual(self.clicks("领取结算"), 4)
        self.assertEqual(self.clicks("难度2"), 1)
        self.assertEqual(self.battle.call_count, 4)

    def test_partial_balance_uses_two_even_if_previous_run_left_three_selected(self):
        menu = daily(71, 2, 2)
        frames = [menu, menu, *round_frames(menu, 2, 2, daily(11, 2, 2), 3), Menu("world", G)]
        result = self.run_frames(frames)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["stamina_after"], 11)
        self.assertEqual(self.clicks("2倍"), 1)
        self.assertEqual(self.clicks("领取结算"), 1)

    def test_no_affordable_run_leaves_without_fighting(self):
        menu = daily(29)
        result = self.run_frames([menu, menu, Menu("hub", G), Menu("world", G)])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["runs"], 0)
        self.click.assert_not_called()
        self.battle.assert_not_called()

    def test_restart_in_unidentified_chest_does_not_claim_it(self):
        result = self.run_frames([Menu("chest", G, stamina=300, cost=90, multiplier=3)])
        self.assertFalse(result["ok"])
        self.click.assert_not_called()

    def test_wrong_prepare_stage_never_starts_battle(self):
        menu = daily(90, 2, 2)
        wrong = Menu("prepare", G, crystal=False, difficulty=2, cost=30, stamina=90)
        result = self.run_frames([menu, menu, menu] + [wrong] * 20)
        self.assertFalse(result["ok"])
        self.assertEqual(self.clicks("开始委托"), 0)

    def test_wrong_multiplier_cost_never_submits(self):
        menu = daily(90, 2, 2)
        frames = [menu, menu, *round_frames(menu, 2, 3, daily(0, 2, 2))]
        bad = replace(frames[-3], cost=30)
        result = self.run_frames(frames[:-3] + [bad] * 20)
        self.assertFalse(result["ok"])
        self.assertIsNone(result["unverified_claim"])
        self.assertEqual(self.clicks("领取结算"), 0)

    def test_transient_timeout_after_click_never_retries_or_counts_claim(self):
        menu = daily(90, 2, 2)
        frames = [menu, menu, *round_frames(menu, 2, 3, daily(0, 2, 2))]
        result = self.run_frames(frames[:-2] + [Menu("chest", G)] * 64)
        self.assertFalse(result["ok"])
        self.assertEqual(self.clicks("领取结算"), 1)
        self.assertEqual(result["stamina_spent"], 0)
        self.assertEqual(result["unverified_claim"]["cost"], 90)
        self.assertIsNone(result["stamina_after"])

    def test_balance_mismatch_after_result_stops_next_run(self):
        menu = daily(90, 2, 2)
        result = self.run_frames([menu, menu, *round_frames(menu, 2, 3, menu), menu, menu])
        self.assertFalse(result["ok"])
        self.assertEqual(result["runs"], 0)
        self.assertEqual(self.clicks("领取结算"), 1)
        self.assertEqual(result["stamina_after"], 90)

    def test_cached_menu_balance_is_refreshed_without_a_second_claim(self):
        menu = daily(90, 2, 2)
        frames = [menu, menu, *round_frames(menu, 2, 3, menu), daily(0, 2, 2), Menu("world", G)]
        result = self.run_frames(frames)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["stamina_after"], 0)
        self.assertEqual(self.clicks("领取结算"), 1)


class CrystalCommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cli = importlib.import_module("azp_macos.cli")

    def test_failure_json_and_exit_code_through_real_parser(self):
        result = {"ok": False, "error": "未能核实余额", "stamina_spent": 30}
        output = StringIO()
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(output):
            with patch("tempfile.gettempdir", return_value=directory), patch("azp_macos.ocr_tpl.get_ocr"):
                with patch("azp_macos.crystal_session.ensure_game") as ensure_game, patch.object(self.cli, "_start_bridge") as start:
                    with patch.object(crystals.CrystalRun, "run", return_value=result):
                        code = self.cli.main(["--browser", "isolated", "--cloud-url", "manjuu", "farm-crystal"])
        self.assertEqual(code, 1)
        start.assert_called_once()
        self.assertEqual(start.call_args.args[0].browser, "isolated")
        ensure_game.assert_called_once()
        self.assertEqual(json.loads(output.getvalue()), result)

    def test_isolated_farm_rejects_a_personal_bridge_even_if_an_official_game_tab_is_open(self):
        output = StringIO()
        client = Mock()
        client.health.return_value = {"ok": True, "attached": True, "url": "https://azurpromilia.manjuu.com/cloudgame/play"}
        with redirect_stdout(output), patch("azp_macos.ocr_tpl.get_ocr"), patch.object(self.cli, "BridgeClient", return_value=client):
            with patch("azp_macos.crystal_session.ensure_game") as game, patch("azp_macos.isolated_chrome.ensure_browser") as launch:
                code = self.cli.main(["--browser", "isolated", "--bridge-port", "19222", "farm-crystal"])
        self.assertNotEqual(code, 0)
        self.assertFalse(json.loads(output.getvalue())["ok"])
        launch.assert_not_called()
        client.shutdown.assert_not_called()
        game.assert_not_called()

    def test_pc_backend_cannot_dispatch_desktop_reward_clicks_on_macos(self):
        output = StringIO()
        with redirect_stdout(output), patch("azp_macos.crystal_session.ensure_game") as ensure_game:
            code = self.cli.main(["--backend", "pc", "farm-crystal"])
        self.assertNotEqual(code, 0)
        self.assertFalse(json.loads(output.getvalue())["ok"])
        ensure_game.assert_not_called()


if __name__ == "__main__":
    unittest.main()
