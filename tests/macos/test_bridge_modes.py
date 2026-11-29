"""Daemon provenance tests avoid browser discovery and real network bindings."""
from __future__ import annotations

from contextlib import ExitStack, redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from azp_macos import bridge, isolated_chrome
from azp_macos.cdp_ws import CDPError

WS = "ws://127.0.0.1:41414/devtools/browser/azp-browser"
PROFILE = Path("/temporary/azp-profile")


class BridgeModeTests(unittest.TestCase):
    def run_server(self, **kwargs):
        output = StringIO()
        with ExitStack() as stack:
            find = stack.enter_context(patch.object(isolated_chrome, "find_browser_ws", return_value=WS))
            stack.enter_context(patch.object(isolated_chrome, "profile_path", return_value=PROFILE))
            discover = stack.enter_context(patch.object(bridge, "discover_browser_ws_url", return_value=WS))
            state = stack.enter_context(patch.object(bridge, "BridgeState"))
            server = stack.enter_context(patch.object(bridge, "ThreadingHTTPServer"))
            stack.enter_context(patch.object(bridge.signal, "signal"))
            writes = stack.enter_context(patch.object(Path, "write_text", autospec=True))
            stack.enter_context(patch.object(Path, "unlink", autospec=True))
            stack.enter_context(redirect_stdout(output))
            bridge.run_bridge_server(**kwargs)
        return find, discover, state, server, writes, output.getvalue()

    def test_isolated_requires_its_exact_verified_endpoint(self):
        find, discover, state, server, writes, output = self.run_server(browser_mode="isolated", ws_url=WS)
        find.assert_called_once_with()
        discover.assert_not_called()
        state.assert_called_once_with(WS, url_match=bridge.DEFAULT_URL_MATCH,
                                      browser_mode="isolated", browser_profile=str(PROFILE))
        server.assert_called_once()
        self.assertEqual(server.call_args.args[0], ("127.0.0.1", 19223))
        self.assertEqual(writes.call_args.args[0].name, "azp_cdp_bridge_19223.pid")
        self.assertNotIn(WS, output)
        self.assertNotIn("Allow", output)

    def test_direct_isolated_entry_resolves_only_managed_endpoint(self):
        _, discover, state, _, _, _ = self.run_server()
        discover.assert_not_called()
        self.assertEqual(state.call_args.kwargs["browser_mode"], "isolated")

    def test_explicit_ws_programmatic_caller_keeps_existing_mode(self):
        find, discover, state, server, writes, output = self.run_server(ws_url=WS)
        find.assert_not_called()
        discover.assert_called_once_with(explicit_ws=WS, port=9222)
        self.assertEqual(state.call_args.kwargs["browser_mode"], "existing")
        self.assertIsNone(state.call_args.kwargs["browser_profile"])
        self.assertEqual(server.call_args.args[0], ("127.0.0.1", 19222))
        self.assertEqual(writes.call_args.args[0], bridge.DEFAULT_PID_FILE)
        self.assertNotIn(WS, output)

    def test_custom_port_keeps_a_distinct_pid_file(self):
        _, _, _, _, writes, _ = self.run_server(ws_url=WS, port=51337)
        self.assertEqual(writes.call_args.args[0].name, "azp_cdp_bridge_51337.pid")

    def test_isolated_refuses_a_supplied_endpoint_from_another_browser(self):
        with patch.object(isolated_chrome, "find_browser_ws", return_value=WS):
            with patch.object(bridge, "BridgeState") as state:
                with self.assertRaisesRegex(CDPError, "does not belong"):
                    bridge.run_bridge_server(browser_mode="isolated", ws_url="ws://127.0.0.1:41414/devtools/browser/other")
        state.assert_not_called()

    def test_isolated_refuses_missing_profile_endpoint_without_discovery(self):
        with patch.object(isolated_chrome, "find_browser_ws", return_value=None):
            with patch.object(bridge, "discover_browser_ws_url") as discover:
                with self.assertRaisesRegex(CDPError, "azp.py bridge start"):
                    bridge.run_bridge_server(browser_mode="isolated", ws_url=WS)
        discover.assert_not_called()

    def test_isolated_refuses_nonloopback_http_listener(self):
        for host in ("0.0.0.0", "192.168.1.2", "example.com"):
            with self.subTest(host=host), patch.object(isolated_chrome, "find_browser_ws") as find:
                with self.assertRaisesRegex(CDPError, "loopback"):
                    bridge.run_bridge_server(host=host, browser_mode="isolated", ws_url=WS)
                find.assert_not_called()

    def test_state_exposes_mode_and_profile_but_defaults_manual_calls_to_existing(self):
        connection = Mock(alive=True, last_error=None)
        connection.call.return_value = {"targetInfos": []}
        with patch.object(bridge, "CDPConnection", return_value=connection):
            state = bridge.BridgeState(WS)
            self.assertEqual(state.health()["browser_mode"], "existing")
            self.assertIsNone(state.health()["browser_profile"])
            isolated = bridge.BridgeState(WS, browser_mode="isolated", browser_profile=str(PROFILE))
            self.assertEqual(isolated.health()["browser_profile"], str(PROFILE))
            self.assertEqual(isolated.health()["protocol_version"], 4)


if __name__ == "__main__":
    unittest.main()
