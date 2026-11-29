"""Offline regressions for macOS cloud lifecycle, CLI bridge startup, and input cleanup."""

from __future__ import annotations

import argparse
import base64
from contextlib import redirect_stderr
import importlib
from io import BytesIO, StringIO
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from azp_macos import bridge, cloud, input_ctl, web_win
from azp_macos.coords import CanvasGeometry


class FakeCDP:
    alive = True
    last_error = None

    def __init__(self, *args, **kwargs):
        self.calls = []
        self.targets = [
            {"type": "page", "targetId": "game", "url": cloud.DEFAULT_URL},
            {"type": "page", "targetId": "other", "url": "https://example.com/"},
        ]

    def add_event_listener(self, callback):
        self.callback = callback

    def call(self, method, params=None, **kwargs):
        self.calls.append((method, params, kwargs))
        if method == "Target.getTargets":
            return {"targetInfos": self.targets}
        if method == "Target.attachToTarget":
            return {"sessionId": "session-" + params["targetId"]}
        if method == "Target.getTargetInfo":
            return {"targetInfo": next(target for target in self.targets if target["targetId"] == params["targetId"])}
        return {}


class BackendTests(unittest.TestCase):
    def test_cloud_presets_and_backend_aliases(self):
        self.assertEqual(cloud.resolve_url("manjuu"), cloud.DEFAULT_URL)
        self.assertEqual(cloud.resolve_url("163"), "https://cg.163.com")
        self.assertEqual(cloud.normalize_backend_name("cloud_web"), "cloud")
        self.assertEqual(cloud.normalize_backend_name(None), "cloud")
        with self.assertRaises(ValueError):
            cloud.resolve_url("javascript:alert(1)")

    def test_cloud_close_checks_current_navigation(self):
        client = Mock()
        client.health.return_value = {"attached": True, "target_id": "game", "url": cloud.DEFAULT_URL}
        client.cdp.return_value = {"targetInfo": {"targetId": "game", "url": "https://example.com/"}}
        result = cloud.CloudBackend(client=client).close()
        self.assertFalse(result["closed"])
        client.release_inputs.assert_not_called()
        self.assertEqual(client.cdp.call_count, 1)

    def test_cloud_close_releases_and_closes_only_the_attached_target(self):
        client = Mock()
        client.health.return_value = {"attached": True, "target_id": "game", "url": cloud.DEFAULT_URL}
        client.cdp.side_effect = [{"targetInfo": {"targetId": "game", "url": cloud.DEFAULT_URL}}, {"success": True}]
        result = cloud.CloudBackend(client=client).close()
        self.assertTrue(result["closed"])
        client.release_inputs.assert_called_once_with()
        client.cdp.assert_called_with("Target.closeTarget", {"targetId": "game"}, browser=True)

    def test_isolated_launch_never_falls_back_to_opening_the_personal_browser(self):
        client = Mock()
        client.health.side_effect = cloud.CDPError("disconnected")
        with patch.object(cloud.subprocess, "run") as open_app:
            with self.assertRaises(cloud.CDPError):
                cloud.CloudBackend(client=client).launch()
        open_app.assert_not_called()

    def test_cloud_launch_attaches_exact_target(self):
        client = Mock()
        client.health.return_value = {
            "ok": True, "attached": True, "target_id": "game", "url": cloud.DEFAULT_URL,
            "protocol_version": bridge.BRIDGE_PROTOCOL_VERSION, "configured_url": cloud.DEFAULT_URL,
        }
        client.targets.return_value = [{"type": "page", "targetId": "game", "url": cloud.DEFAULT_URL}]
        client.reattach.return_value = client.health.return_value
        client.cdp.return_value = {"targetInfo": {"targetId": "game", "url": cloud.DEFAULT_URL}}
        with patch.object(web_win, "resize_chrome_window", return_value={}):
            result = cloud.CloudBackend(client=client).launch()
        self.assertFalse(result["created"])
        client.reattach.assert_called_once_with(target_id="game", configured_url=cloud.DEFAULT_URL)

    def test_cloud_launch_uses_live_url_instead_of_stale_health(self):
        client = Mock()
        old = {"ok": True, "attached": True, "target_id": "old", "url": cloud.DEFAULT_URL,
               "protocol_version": bridge.BRIDGE_PROTOCOL_VERSION}
        new = {**old, "target_id": "new", "configured_url": cloud.DEFAULT_URL}
        client.health.side_effect = [old, new]
        client.targets.return_value = [{"type": "page", "targetId": "old", "url": "https://example.com/mail"}]
        client.reattach.return_value = new
        def cdp(method, params, browser):
            if method == "Target.createTarget":
                return {"targetId": "new"}
            return {"targetInfo": {"targetId": "new", "url": cloud.DEFAULT_URL}}
        client.cdp.side_effect = cdp
        with patch.object(web_win, "resize_chrome_window", return_value={}):
            result = cloud.CloudBackend(client=client).launch()
        self.assertTrue(result["created"])
        client.reattach.assert_called_once_with(target_id="new", configured_url=cloud.DEFAULT_URL)

    def test_cloud_close_remembers_custom_url_after_a_separate_cli_invocation(self):
        client = Mock()
        client.health.return_value = {
            "attached": True, "target_id": "custom", "configured_url": "https://example.com/game",
        }
        client.cdp.side_effect = [
            {"targetInfo": {"targetId": "custom", "url": "https://example.com/game/session"}},
            {"success": True},
        ]
        self.assertTrue(cloud.CloudBackend(client=client).close()["closed"])
        client.cdp.assert_called_with("Target.closeTarget", {"targetId": "custom"}, browser=True)

    def test_cloud_close_rejects_navigation_outside_a_remembered_custom_base(self):
        client = Mock()
        client.health.return_value = {
            "attached": True, "target_id": "custom", "configured_url": "https://example.com/game",
        }
        client.cdp.return_value = {"targetInfo": {"targetId": "custom", "url": "https://example.com/mail"}}
        self.assertFalse(cloud.CloudBackend(client=client).close()["closed"])
        client.release_inputs.assert_not_called()
        self.assertEqual(client.cdp.call_count, 1)

    def test_cloud_failed_attachment_closes_created_target_and_restores_previous(self):
        client = Mock()
        old = {"ok": True, "attached": True, "target_id": "old", "url": "https://example.com/game",
               "configured_url": "https://example.com/game", "protocol_version": bridge.BRIDGE_PROTOCOL_VERSION}
        client.health.return_value = old
        client.targets.return_value = [{"type": "page", "targetId": "old", "url": "https://example.com/game"}]
        client.reattach.side_effect = [
            {"attached": True, "target_id": "wrong", "configured_url": cloud.DEFAULT_URL}, old,
        ]
        def cdp(method, params, browser):
            if method == "Target.createTarget":
                return {"targetId": "new"}
            if method == "Target.closeTarget":
                return {"success": True}
            return {"targetInfo": {"targetId": "new", "url": cloud.DEFAULT_URL}}
        client.cdp.side_effect = cdp
        with patch.object(web_win, "resize_chrome_window") as resize:
            with self.assertRaisesRegex(bridge.CDPError, "different cloud target"):
                cloud.CloudBackend(client=client).launch()
        resize.assert_not_called()
        client.cdp.assert_any_call("Target.closeTarget", {"targetId": "new"}, browser=True)
        client.reattach.assert_called_with(target_id="old", configured_url=old["configured_url"])

    def test_bridge_remembers_and_validates_the_configured_target_url(self):
        with patch.object(bridge, "CDPConnection", FakeCDP):
            state = bridge.BridgeState("ws://localhost/example")
        result = state.attach_matching_target(target_id="game", configured_url=cloud.DEFAULT_URL)
        self.assertEqual(result["configured_url"], cloud.DEFAULT_URL)
        result = state.attach_matching_target(target_id="other", configured_url=cloud.DEFAULT_URL)
        self.assertFalse(result["attached"])
        self.assertEqual(state.target_id, "game")
        self.assertEqual(state.health()["configured_url"], cloud.DEFAULT_URL)

    def test_bridge_tracks_and_releases_held_inputs_across_clients(self):
        with patch.object(bridge, "CDPConnection", FakeCDP):
            state = bridge.BridgeState("ws://localhost/example")
        state.call_cdp("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "w", "code": "KeyW"})
        state.call_cdp("Input.dispatchMouseEvent", {"type": "mousePressed", "button": "left", "x": 1, "y": 2})
        self.assertEqual(state.health()["held_keys"], ["KeyW"])
        result = state.release_inputs()
        self.assertEqual(result["released"], 2)
        self.assertEqual(state.health()["held_keys"], [])
        self.assertEqual(state.health()["held_buttons"], [])

    def test_bridge_switch_releases_old_session_and_detaches_it(self):
        with patch.object(bridge, "CDPConnection", FakeCDP):
            state = bridge.BridgeState("ws://localhost/example")
        state.call_cdp("Input.dispatchKeyEvent", {"type": "rawKeyDown", "code": "KeyW"})
        state.attach_matching_target(target_id="other")
        release = next(call for call in state.conn.calls if call[1] and call[1].get("type") == "keyUp")
        self.assertEqual(release[2]["session_id"], "session-game")
        self.assertEqual(state.session_id, "session-other")
        self.assertIn(("Target.detachFromTarget", {"sessionId": "session-game"}, {"timeout": 5.0}), state.conn.calls)

    def test_bridge_keeps_press_state_when_delivery_times_out(self):
        with patch.object(bridge, "CDPConnection", FakeCDP):
            state = bridge.BridgeState("ws://localhost/example")
        with patch.object(state.conn, "call", side_effect=bridge.CDPError("timeout")):
            with self.assertRaises(bridge.CDPError):
                state.call_cdp("Input.dispatchKeyEvent", {"type": "rawKeyDown", "code": "KeyW"})
        self.assertEqual(state.health()["held_keys"], ["KeyW"])
        self.assertEqual(state.release_inputs()["released"], 1)

    def test_hold_chord_releases_every_key_on_interrupt(self):
        client = Mock()
        with patch.object(input_ctl.time, "sleep", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                input_ctl.hold_keys(client, ["w", "shift"], 10)
        events = [call.args[1] for call in client.cdp.call_args_list]
        self.assertEqual([event["type"] for event in events], ["rawKeyDown", "rawKeyDown", "keyUp", "keyUp"])
        self.assertEqual(events[-1]["code"], "KeyW")
        self.assertNotIn("nativeVirtualKeyCode", events[0])

    def test_click_releases_alt_after_mouse_dispatch_error(self):
        client = Mock()
        def fail_mouse(method, params):
            if method == "Input.dispatchMouseEvent":
                raise RuntimeError("disconnected")
        client.cdp.side_effect = fail_mouse
        with patch.object(input_ctl.time, "sleep"):
            with self.assertRaises(RuntimeError):
                input_ctl.click(client, 100, 100, alt=True, geom=CanvasGeometry(1920, 1080, 0, 0, 1920, 1080))
        key_events = [call.args[1]["type"] for call in client.cdp.call_args_list if call.args[0] == "Input.dispatchKeyEvent"]
        self.assertEqual(key_events, ["rawKeyDown", "keyUp"])

    def test_mac_idle_uses_hid_independently_of_page_focus(self):
        client = Mock()
        with patch.object(web_win, "system_user_idle_sec", return_value=12.5):
            self.assertEqual(web_win.get_user_idle_sec(client), 12.5)
        client.eval.assert_not_called()

    def test_foreground_state_ignores_emulated_document_focus(self):
        state = {"visibility": "visible", "has_focus": True}
        with patch.object(web_win.sys, "platform", "darwin"):
            with patch.object(web_win, "frontmost_bundle_id", return_value="com.openai.codex"):
                self.assertFalse(web_win.is_game_foreground(None, page=state))
            with patch.object(web_win, "frontmost_bundle_id", return_value="com.google.Chrome"):
                self.assertTrue(web_win.is_game_foreground(None, page=state))
                self.assertFalse(web_win.is_game_foreground(None, page={**state, "visibility": "hidden"}))

    def test_capture_fallback_preserves_canvas_geometry(self):
        buffer = BytesIO()
        Image.new("RGB", (1280, 720)).save(buffer, format="PNG")
        client = Mock()
        client.eval.return_value = {
            "w": 1920, "h": 1080, "rx": 10, "ry": 20, "rw": 1280, "rh": 720,
            "dpr": 2, "data": None,
        }
        client.cdp.return_value = {"data": base64.b64encode(buffer.getvalue()).decode("ascii")}
        image, geometry = web_win.capture_canvas_pil(client, fmt="png", scale=0.5)
        self.assertEqual(image.size, (960, 540))
        self.assertEqual(geometry.width, 1920)
        self.assertEqual(geometry.ref_to_css(960, 540), (650, 380))
        params = client.cdp.call_args.args[1]
        self.assertNotIn("quality", params)
        self.assertEqual(params["clip"], {"x": 10, "y": 20, "width": 1280, "height": 720, "scale": 1})

    def test_cli_rejects_non_loopback_bridge_host_in_both_modes(self):
        cli = importlib.import_module("azp_macos.cli")
        for browser in ("isolated", "existing"):
            for bad_host in ("0.0.0.0", "192.168.1.10", "example.com"):
                args = argparse.Namespace(
                    backend="cloud", browser=browser, bridge_host=bad_host, bridge_port=19222, cmd="status",
                )
                with self.subTest(browser=browser, host=bad_host):
                    with self.assertRaises(ValueError):
                        cli._bridge_client(args)
            for good_host in ("127.0.0.1", "localhost", "::1"):
                args = argparse.Namespace(
                    backend="cloud", browser=browser, bridge_host=good_host, bridge_port=19222, cmd="status",
                )
                with self.subTest(browser=browser, host=good_host):
                    client = cli._bridge_client(args)
                    self.assertIn(good_host, client.base_url)

    def test_start_bridge_existing_waits_past_10s_and_prints_approval_notice(self):
        cli = importlib.import_module("azp_macos.cli")
        args = argparse.Namespace(
            backend="cloud", browser="existing", bridge_host="127.0.0.1", bridge_port=19222,
            cloud_url=None, cmd="bridge",
        )
        proc = Mock(pid=4321)
        proc.poll.return_value = None
        client = Mock()
        # Initial health fails, then fails past 10s (at t=15s, 60s), then succeeds at t=65s.
        client.health.side_effect = [
            bridge.CDPError("not running"),
            bridge.CDPError("waiting approval"),
            bridge.CDPError("still waiting"),
            {"ok": True, "browser_mode": "existing", "pid": 4321, "protocol_version": bridge.BRIDGE_PROTOCOL_VERSION},
        ]
        # Monotonic calls: deadline init (0), loop checks (15, 60, 65).
        times = iter([0.0, 15.0, 60.0, 65.0])
        stderr = StringIO()
        with redirect_stderr(stderr), patch.object(cli, "_bridge_client", return_value=client):
            with patch.object(cli.subprocess, "Popen", return_value=proc), patch.object(cli.time, "sleep"):
                with patch.object(cli.time, "monotonic", side_effect=lambda: next(times)):
                    result, fg_proc = cli._start_bridge_locked(args, "cloudgame", 9222, None, False, None)
        self.assertTrue(result["started"])
        self.assertIsNone(fg_proc)
        self.assertIn("approval", stderr.getvalue().lower())
        proc.terminate.assert_not_called()

    def test_start_bridge_isolated_uses_fast_timeout_and_cleans_up(self):
        cli = importlib.import_module("azp_macos.cli")
        args = argparse.Namespace(
            backend="cloud", browser="isolated", bridge_host="127.0.0.1", bridge_port=19223,
            cloud_url=None, cmd="bridge",
        )
        proc = Mock(pid=9876)
        proc.poll.return_value = None
        client = Mock()
        client.health.side_effect = bridge.CDPError("not running")
        # Isolated timeout is 15s: deadline init (0.0), one loop pass (5.0), then past timeout (16.0).
        times = iter([0.0, 5.0, 16.0])
        with patch.object(cli, "_bridge_client", return_value=client):
            with patch.object(cli.isolated_chrome, "ensure_browser", return_value="ws://127.0.0.1:9999/devtools/browser/id"):
                with patch.object(cli.subprocess, "Popen", return_value=proc), patch.object(cli.time, "sleep"):
                    with patch.object(cli.time, "monotonic", side_effect=lambda: next(times)):
                        with self.assertRaises(bridge.CDPError):
                            cli._start_bridge_locked(args, "cloudgame", 9222, None, False, None)
        proc.terminate.assert_called_once_with()

    def test_start_bridge_foreground_does_not_prematurely_kill_proc(self):
        cli = importlib.import_module("azp_macos.cli")
        args = argparse.Namespace(
            backend="cloud", browser="existing", bridge_host="127.0.0.1", bridge_port=19222,
            cloud_url=None, cmd="bridge",
        )
        proc = Mock(pid=5555)
        proc.poll.return_value = None
        client = Mock()
        client.health.side_effect = bridge.CDPError("waiting approval")
        # Deadline init (0.0), one check (100.0), then past deadline (301.0) while proc is still alive.
        times = iter([0.0, 100.0, 301.0])
        stderr = StringIO()
        with redirect_stderr(stderr), patch.object(cli, "_bridge_client", return_value=client):
            with patch.object(cli.subprocess, "Popen", return_value=proc), patch.object(cli.time, "sleep"):
                with patch.object(cli.time, "monotonic", side_effect=lambda: next(times)):
                    result, fg_proc = cli._start_bridge_locked(args, "cloudgame", 9222, None, True, None)
        self.assertIs(fg_proc, proc)
        self.assertTrue(result["foreground"])
        self.assertIn("approval", stderr.getvalue().lower())
        proc.terminate.assert_not_called()


if __name__ == "__main__":
    unittest.main()
