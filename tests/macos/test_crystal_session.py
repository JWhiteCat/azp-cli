"""Session startup checks use simulated pages and send no game input."""

from __future__ import annotations

import sys
import itertools
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from azp_macos import crystal_session
from azp_macos.cdp_ws import CDPError
from azp_macos.coords import CanvasGeometry


URL = "https://azurpromilia.manjuu.com/cloudgame/play"
GEOMETRY = CanvasGeometry(1920, 880, 0, 0, 1728, 793)


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.health.return_value = {"ok": True, "attached": True, "target_id": "game", "configured_url": URL}
        self.client.cdp.return_value = {"targetInfo": {"targetId": "game", "url": URL}}
        self.launch = Mock()
        self.page = {"url": URL, "canvas": {"width": 1920, "height": 880}}
        self.image = Image.new("RGB", (1920, 880), (70, 110, 60))

    def run_session(self, pages=None, ocr=None, loading=None, lobby=None, timeout=30):
        with patch.object(crystal_session.web_win, "get_web_state", side_effect=pages or [self.page]):
            with patch.object(crystal_session.web_win, "capture_canvas_pil", return_value=(self.image, GEOMETRY)):
                with patch.object(crystal_session.ocr_tpl, "ocr_roi", side_effect=ocr or [{"items": [], "joined": ""}]):
                    with patch.object(crystal_session.vision, "is_loading_screen", side_effect=loading or [(False, {})]):
                        with patch.object(crystal_session, "_lobby_state", side_effect=lobby or [{"text": "", "start": False, "login": False}]):
                            with patch.object(crystal_session.time, "sleep"):
                                crystal_session.ensure_game(self.client, self.launch, timeout=timeout)

    def test_reuses_official_canvas_without_resizing_or_input(self):
        self.run_session()
        self.launch.assert_not_called()
        self.client.eval.assert_not_called()
        self.assertTrue(all(call.args[0] == "Target.getTargetInfo" for call in self.client.cdp.call_args_list))

    def test_stale_health_url_is_rechecked_before_launch(self):
        self.client.cdp.side_effect = [
            {"targetInfo": {"targetId": "game", "url": "https://example.com"}},
            {"targetInfo": {"targetId": "game", "url": URL}},
            {"targetInfo": {"targetId": "game", "url": URL}},
        ]
        self.run_session()
        self.launch.assert_called_once_with()

    def test_missing_bridge_calls_supplied_launcher(self):
        self.client.health.side_effect = [CDPError("not running"), self.client.health.return_value, self.client.health.return_value]
        self.run_session()
        self.launch.assert_called_once_with()

    def test_untrusted_configured_url_cannot_reuse_tab(self):
        self.client.health.return_value["configured_url"] = "https://example.com"
        with self.assertRaisesRegex(RuntimeError, "official cloud"):
            self.run_session()
        self.launch.assert_called_once_with()
        self.client.cdp.assert_not_called()

    def test_changed_target_id_is_rejected(self):
        self.client.cdp.return_value = {"targetInfo": {"targetId": "different", "url": URL}}
        with self.assertRaises(RuntimeError):
            self.run_session()
        self.client.eval.assert_not_called()

    def test_lobby_then_exact_title_then_loading(self):
        no_canvas = {"url": URL, "canvas": None}
        title = {"items": [{"text": "开始旅程", "center": [960, 880]}], "joined": "开始旅程"}
        empty = {"items": [], "joined": ""}
        with patch.object(crystal_session, "_start_lobby", return_value=True) as start:
            with patch.object(crystal_session.input_ctl, "click") as click:
                self.run_session(
                    pages=[no_canvas, self.page, self.page, self.page],
                    ocr=[title, empty, empty], loading=[(True, {}), (False, {})],
                    lobby=[{"start": True}, {}, {}, {}],
                )
        start.assert_called_once_with(self.client)
        click.assert_called_once_with(self.client, 960, 880, anchor="stretch", geom=GEOMETRY)

    def test_title_start_is_not_repeated_while_it_stays_visible(self):
        title = {"items": [{"text": "开始旅程", "center": [960, 880]}], "joined": "开始旅程"}
        with patch.object(crystal_session.input_ctl, "click") as click:
            self.run_session(pages=[self.page] * 3, ocr=[title, title, {"items": [], "joined": ""}], lobby=[{}] * 3)
        self.assertEqual(click.call_count, 1)

    def test_manual_login_is_reported_without_click(self):
        with patch.object(crystal_session, "_start_lobby") as start:
            with self.assertRaisesRegex(RuntimeError, "Log in"):
                self.run_session(pages=[{"url": URL, "canvas": None}], lobby=[{"text": "请输入验证码", "login": True}])
        start.assert_not_called()

    def test_initial_login_restores_then_starts_without_manual_intervention(self):
        no_canvas = {"url": URL, "canvas": None}
        with patch.object(crystal_session, "_start_lobby", return_value=True) as start:
            self.run_session(pages=[no_canvas, no_canvas, self.page],
                             lobby=[{"login": True}, {"start": True}, {}])
        start.assert_called_once_with(self.client)

    def test_persistent_standalone_login_reports_error_after_restore_grace(self):
        with patch.object(crystal_session, "_start_lobby") as start:
            with patch.object(crystal_session.time, "monotonic", side_effect=itertools.count()):
                with self.assertRaisesRegex(RuntimeError, "Log in"):
                    self.run_session(pages=itertools.repeat({"url": URL, "canvas": None}),
                                     lobby=itertools.repeat({"login": True}))
        start.assert_not_called()

    def test_play_time_error_has_actionable_result(self):
        with self.assertRaisesRegex(RuntimeError, "play time"):
            self.run_session(pages=[{"url": URL, "canvas": None}], lobby=[{"text": "免费时长已用完"}])

    def test_unavailable_time_or_maintenance_blocks_start_behind_modal(self):
        for text in ("时长不足，请充值", "服务器维护中", "正在维护"):
            with self.subTest(text=text):
                with patch.object(crystal_session, "_start_lobby") as start:
                    with self.assertRaisesRegex(RuntimeError, "play time"):
                        self.run_session(pages=[{"url": URL, "canvas": None}],
                                         lobby=[{"text": text, "start": True}])
                start.assert_not_called()

    def test_active_queue_blocks_background_start_button(self):
        for text in ("正在排队", "排队中", "前方还有 12 人"):
            with self.subTest(text=text):
                with patch.object(crystal_session, "_start_lobby") as start:
                    self.run_session(pages=[{"url": URL, "canvas": None}, self.page],
                                     lobby=[{"text": text, "start": True}, {}])
                start.assert_not_called()

    def test_verification_login_blocks_start_behind_dialog(self):
        with patch.object(crystal_session, "_start_lobby") as start:
            with self.assertRaisesRegex(RuntimeError, "Log in"):
                self.run_session(pages=[{"url": URL, "canvas": None}],
                                 lobby=[{"text": "验证码登录", "start": True}])
        start.assert_not_called()

    def test_occluded_start_can_retry_after_modal_disappears(self):
        no_canvas = {"url": URL, "canvas": None}
        with patch.object(crystal_session, "_start_lobby", side_effect=[False, True]) as start:
            self.run_session(pages=[no_canvas, no_canvas, self.page],
                             lobby=[{"start": True}, {"start": True}, {}])
        self.assertEqual(start.call_count, 2)

    def test_idle_disconnect_is_scoped_before_lobby_start(self):
        with patch.object(crystal_session, "_dismiss_idle_disconnect", return_value=True) as dismiss:
            with patch.object(crystal_session, "_start_lobby", return_value=True) as start:
                self.run_session(
                    pages=[{"url": URL, "canvas": None}] * 2 + [self.page],
                    lobby=[{"text": "长时间未操作，连接已断开(1020)", "start": True}, {"start": True}, {}],
                )
        dismiss.assert_called_once_with(self.client)
        start.assert_called_once_with(self.client)

    def test_other_error_with_confirm_does_not_receive_input(self):
        with patch.object(crystal_session, "_dismiss_idle_disconnect") as dismiss:
            clock = iter([0.0, 0.1, 0.9])
            with patch.object(crystal_session.time, "monotonic", side_effect=lambda: next(clock)):
                with self.assertRaisesRegex(RuntimeError, "Timed out"):
                    self.run_session(pages=[{"url": URL, "canvas": None}],
                                     lobby=[{"text": "错误1020 确认充值"}], timeout=0.5)
        dismiss.assert_not_called()
        self.client.eval.assert_not_called()

    def test_queue_wait_is_bounded(self):
        clock = iter([0.0, 0.1, 0.9])
        with patch.object(crystal_session.time, "monotonic", side_effect=lambda: next(clock)):
            with self.assertRaisesRegex(RuntimeError, "Timed out"):
                self.run_session(pages=[{"url": URL, "canvas": None}], lobby=[{"text": "排队中"}], timeout=0.5)

    def test_similar_title_text_does_not_get_clicked(self):
        with patch.object(crystal_session.input_ctl, "click") as click:
            self.run_session(ocr=[{"items": [{"text": "购买开始旅程礼包", "center": [960, 500]}], "joined": "购买开始旅程礼包"}])
        click.assert_not_called()

    def test_official_path_checks(self):
        for valid in (URL, "https://azurpromilia.manjuu.com/cloud/", "https://azurpromilia.manjuu.com/cloudgame/session"):
            self.assertTrue(crystal_session.is_official_game_url(valid))
        for invalid in ("http://azurpromilia.manjuu.com/cloudgame", "https://azurpromilia.manjuu.com.evil/cloudgame",
                        "https://azurpromilia.manjuu.com/cloudgames", "https://azurpromilia.manjuu.com/account"):
            self.assertFalse(crystal_session.is_official_game_url(invalid))


if __name__ == "__main__":
    unittest.main()
