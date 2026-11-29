"""Commission perception regressions using recorded UI and native coordinates."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from azp_macos import crystal_ui, ocr_tpl  # noqa: E402
from azp_macos.coords import CanvasGeometry  # noqa: E402
from azp_macos.crystal_ui import Label, parse_screen  # noqa: E402

FIXTURES = ROOT / "snaps" / "fixtures"


def label(text: str, center=(700, 400), width=100, height=20) -> Label:
    x, y = center
    return Label(text, (x - width / 2, y - height / 2, x + width / 2, y + height / 2))


def chest_labels(geom: CanvasGeometry, multiplier=1, cost=30, options=False):
    items = [label("打开宝箱", geom.map_point(520, 300, "center")),
             label("领取结算", geom.map_point(1380, 750, "center")),
             label("不领取结算", geom.map_point(1110, 750, "center")),
             label("300/300", (geom.width * 0.94, geom.height * 0.05)),
             label(f"获取宝箱需要消耗{cost}", geom.map_point(840, 410, "center")),
             label(f"消耗{multiplier}倍领取", geom.map_point(1250, 410, "center"))]
    if options:
        items += [label(f"消耗{n}倍领取", geom.map_point(1250, y, "center"))
                  for n, y in enumerate((458, 502, 547), 1)]
    return items


class CrystalUITests(unittest.TestCase):
    def test_exact_positive_reward_button(self):
        image = Image.new("RGB", (1920, 1080), (65, 90, 80))
        negative = label("不领取结算", (700, 700))
        screen = parse_screen(image, labels=[label("打开宝箱"), negative, label("消耗1倍领取")])
        self.assertIsNone(screen.point("领取结算"))
        screen.labels += (label("领取结算", (1100, 750)),)  # Misread negative option
        self.assertIsNone(screen.point("领取结算"))
        screen.labels += (label("领取并结算", (1380, 750)),)
        self.assertEqual(screen.point("领取结算"), (1380, 750))

    def test_cost_and_multiplier_are_read_from_selected_control(self):
        for width, height in ((1920, 1080), (1920, 880), (1280, 720)):
            with self.subTest(size=(width, height)):
                image = Image.new("RGB", (width, height), (65, 90, 80))
                geom = CanvasGeometry(width, height, 0, 0, width, height)
                screen = parse_screen(image, geom, chest_labels(geom, options=True))
                self.assertEqual(screen.kind, "chest")
                self.assertEqual(screen.stamina, 300)
                self.assertEqual(screen.cost, 30)
                self.assertEqual(screen.multiplier, 1)
                self.assertTrue(screen.dropdown_open)
                self.assertEqual(screen.multiplier_option(3), geom.map_point(1250, 547, "center"))
                closed = parse_screen(image, geom, chest_labels(geom, multiplier=3, cost=90))
                self.assertEqual(closed.multiplier, 3)
                self.assertEqual(closed.cost, 90)
                self.assertFalse(closed.dropdown_open)
                self.assertIsNone(closed.multiplier_option(1))

    def test_wrong_selected_material_is_separate_from_left_card(self):
        image = Image.new("RGB", (1920, 1080), (65, 90, 80))
        screen = parse_screen(image, labels=[label("单人挑战"), label("多人挑战"),
                                            label("银光闪闪", (1650, 250)),
                                            label("结晶萃取", (450, 700))])
        self.assertEqual(screen.kind, "daily")
        self.assertFalse(screen.crystal)
        self.assertEqual(screen.point("结晶萃取"), (450, 700))
        self.assertIsNone(screen.tier_point(2))

    def test_splitted_prepare_cost_and_unknown_cost(self):
        image = Image.new("RGB", (1200, 550), (65, 90, 80))
        items = [label("开始委托", (900, 480)), label("结晶萃取", (270, 120)),
                 label("领取奖励需要消耗", (310, 374), 86), label("心30", (380, 374), 36)]
        self.assertEqual(parse_screen(image, labels=items).cost, 30)
        self.assertIsNone(parse_screen(image, labels=items[:-1]).cost)

    def test_cost_ocr_jitter_and_no_false_positives(self):
        image = Image.new("RGB", (1200, 550), (65, 90, 80))
        # RapidOCR 1.2.3 jitter on prepare_ii ("领取奖励需斐消毛" + adjacent "30")
        jitter_split = [
            label("开始委托", (900, 480)),
            label("结晶萃取", (270, 120)),
            label("90秒内完成挑战", (300, 250)),
            label("领取奖励需斐消毛", (305, 374), 86),
            label("30", (383, 374), 20),
        ]
        self.assertEqual(parse_screen(image, labels=jitter_split).cost, 30)
        # Inline OCR jitter on daily/prepare
        jitter_inline = [
            label("单人挑战"), label("多人挑战"),
            label("领取奖励需斐消毛30", (980, 312), 96),
        ]
        self.assertEqual(parse_screen(image, labels=jitter_inline).cost, 30)
        # Non-cost labels with numbers (multiplier, stamina, challenge timer) must not set cost
        no_cost = [
            label("打开宝箱", (330, 150)),
            label("领取结算", (820, 380)),
            label("300/300", (1100, 25)),
            label("消耗3倍领取", (740, 208)),
            label("90秒内完成挑战", (300, 250)),
        ]
        self.assertIsNone(parse_screen(image, labels=no_cost).cost)

    def test_stamina_allows_overflow_and_rejects_zero_max(self):
        image = Image.new("RGB", (1200, 550), (65, 90, 80))
        for text, expected in (("260/240", 260), ("1000/240", 1000), ("0/240", 0), ("0/0", None)):
            with self.subTest(stamina=text):
                items = [label("开始委托", (900, 480)), label(text, (1100, 25))]
                self.assertEqual(parse_screen(image, labels=items).stamina, expected)

    def test_star_conditions_do_not_mark_completed_battle(self):
        image = Image.new("RGB", (1200, 550), (65, 90, 80))
        items = [label("挑战目标", (60, 50)), label("完成委托", (60, 94)),
                 label("未有角色处于倒地状态", (100, 112))]
        screen = parse_screen(image, labels=items)
        self.assertEqual(screen.kind, "battle")
        self.assertFalse(screen.challenge_complete)
        self.assertFalse(screen.challenge_started)
        screen = parse_screen(image, labels=items + [label("击败敌人波次1/2", (100, 70))])
        self.assertTrue(screen.challenge_started)
        self.assertFalse(screen.challenge_complete)
        screen = parse_screen(image, labels=items + [label("打开宝箱，领取任务奖励", (100, 70))])
        self.assertTrue(screen.challenge_complete)

    def test_alternate_hub_tab(self):
        image = Image.new("RGB", (1200, 550), (65, 90, 80))
        items = [label("委托", (40, 25)), label("地区委托", (510, 530)), label("星协集会", (690, 530))]
        self.assertEqual(parse_screen(image, labels=items).kind, "hub")

    def test_recorded_tier_selection_and_lock_glyphs(self):
        cases = (("daily_i", 1, (1,)), ("daily_ii", 2, (1, 2)),
                 ("prepare_i", 1, (1,)), ("prepare_ii", 2, (1, 2)))
        for name, selected, unlocked in cases:
            with self.subTest(screen=name):
                image = Image.open(FIXTURES / ("crystal_" + name + ".jpg")).convert("RGB")
                items = ([label("单人挑战"), label("多人挑战"), label("结晶萃取", (1040, 160))]
                         if name.startswith("daily") else [label("开始委托"), label("结晶萃取", (300, 120))])
                screen = parse_screen(image, labels=items)
                self.assertEqual(screen.difficulty, selected)
                self.assertEqual(screen.available_difficulties, unlocked)
                if screen.kind == "daily":
                    self.assertEqual(screen.tier_point(2) is not None, 2 in unlocked)

    def test_native_ocr_coordinates_survive_upscale(self):
        image = Image.new("RGB", (1200, 550), (65, 90, 80))
        raw = [[[[100, 100], [200, 100], [200, 140], [100, 140]], "测试", 0.99]]
        with patch.object(ocr_tpl, "get_ocr", return_value=lambda frame: (raw, 0)):
            result = crystal_ui.read_labels(image)
        self.assertAlmostEqual(result[0].center[0], 93.75)
        self.assertAlmostEqual(result[0].center[1], 75)


@unittest.skipUnless(ocr_tpl.is_ocr_available(), "RapidOCR is optional")
class RecordedOCRTests(unittest.TestCase):
    def test_real_prepare_and_reward_dialogs(self):
        cases = (("daily_i", "daily", 300, 30, None, 1),
                 ("daily_ii", "daily", 270, 30, None, 2),
                 ("prepare_i", "prepare", 300, 30, None, 1),
                 ("prepare_ii", "prepare", 270, 30, None, 2),
                 ("chest_dropdown", "chest", 270, 30, 1, None),
                 ("chest_triple", "chest", 270, 90, 3, None))
        for name, kind, stamina, cost, multiplier, tier in cases:
            with self.subTest(screen=name):
                screen = parse_screen(Image.open(FIXTURES / ("crystal_" + name + ".jpg")))
                self.assertEqual((screen.kind, screen.stamina, screen.cost, screen.multiplier, screen.difficulty),
                                 (kind, stamina, cost, multiplier, tier))
                button = {"daily": "单人挑战", "prepare": "开始委托", "chest": "领取结算"}[kind]
                self.assertIsNotNone(screen.point(button))
                if kind in ("daily", "prepare"):
                    self.assertTrue(screen.crystal)
                if name == "chest_dropdown":
                    self.assertTrue(screen.dropdown_open)


if __name__ == "__main__":
    unittest.main()
