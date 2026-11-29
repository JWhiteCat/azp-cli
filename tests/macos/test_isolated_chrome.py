"""Dedicated browser discovery and startup regression checks without personal Chrome."""
from __future__ import annotations

from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from azp_macos import isolated_chrome
from azp_macos.cdp_ws import CDPError


class IsolatedChromeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.profile = self.root / "AZP" / "Chrome"
        self.profile.mkdir(parents=True)
        self.binary = self.root / "fake-chrome"
        self.binary.write_text("#!/bin/sh\nexit 0\n")
        self.binary.chmod(0o700)
        self.env = patch.dict(os.environ, {"AZP_CHROME_BINARY": str(self.binary),
                                          "AZP_CHROME_USER_DATA_DIR": str(self.profile)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def write_endpoint(self, port="12345", path="/devtools/browser/browser-uuid"):
        (self.profile / "DevToolsActivePort").write_text(port + "\n" + path + "\n")

    def mock_version(self, value):
        opener = Mock()
        opener.open.return_value.__enter__ = lambda *args: BytesIO(json.dumps(value).encode())
        opener.open.return_value.__exit__ = lambda *args: None
        context = patch.object(isolated_chrome.urllib.request, "build_opener", return_value=opener)
        context.start()
        self.addCleanup(context.stop)
        return opener

    def test_profile_default_is_separate_and_override_is_explicit(self):
        with patch.dict(os.environ, {"AZP_CHROME_USER_DATA_DIR": ""}):
            self.assertEqual(isolated_chrome.profile_path(),
                             Path.home() / "Library/Application Support/AZP/Chrome")
        self.assertEqual(isolated_chrome.profile_path(), self.profile)

    def test_personal_directory_its_children_and_symlinks_are_rejected(self):
        home = self.root / "home"
        normal = home / "Library/Application Support/Google/Chrome"
        normal.mkdir(parents=True)
        candidates = [normal, normal / "Default", home]
        alias = self.root / "link"
        try:
            alias.symlink_to(normal)
            candidates.extend([alias, alias / "Profile 1"])
        except OSError:
            if sys.platform != "win32":
                raise
        with patch.object(isolated_chrome.Path, "home", return_value=home):
            for candidate in candidates:
                with self.subTest(candidate=candidate):
                    with self.assertRaises(ValueError):
                        isolated_chrome.profile_path(candidate)
        self.assertFalse((normal / "azp-launch.lock").exists())

    def test_endpoint_matches_exact_uuid_and_loopback_port(self):
        self.write_endpoint()
        opener = self.mock_version({"webSocketDebuggerUrl": "ws://localhost:12345/devtools/browser/browser-uuid"})
        self.assertEqual(isolated_chrome.find_browser_ws(), "ws://127.0.0.1:12345/devtools/browser/browser-uuid")
        self.assertEqual(opener.open.call_args.args[0], "http://127.0.0.1:12345/json/version")

    def test_stale_port_reuse_and_remote_redirect_urls_are_rejected(self):
        self.write_endpoint()
        for actual in ("ws://127.0.0.1:12345/devtools/browser/other-browser",
                       "ws://127.0.0.1:12346/devtools/browser/browser-uuid",
                       "ws://example.com:12345/devtools/browser/browser-uuid",
                       "ws://127.0.0.1:12345/devtools/browser/browser-uuid?extra=1",
                       "ws://user:pass@127.0.0.1:12345/devtools/browser/browser-uuid"):
            with self.subTest(actual=actual):
                self.mock_version({"webSocketDebuggerUrl": actual})
                self.assertIsNone(isolated_chrome.find_browser_ws())

    def test_invalid_discovery_file_cannot_choose_an_http_request(self):
        for port, endpoint in (("0", "/devtools/browser/id"), ("65536", "/devtools/browser/id"),
                               ("12345", "https://example.com"), ("12345", "/json/version")):
            self.write_endpoint(port, endpoint)
            with patch.object(isolated_chrome.urllib.request, "build_opener") as opener:
                self.assertIsNone(isolated_chrome.find_browser_ws())
            opener.assert_not_called()

    def test_live_endpoint_is_reused_without_launch(self):
        with patch.object(isolated_chrome, "find_browser_ws", return_value="ws://127.0.0.1:12345/devtools/browser/existing"):
            with patch.object(isolated_chrome.subprocess, "Popen") as launch:
                result = isolated_chrome.ensure_browser(initial_url="https://example.com/game")
        self.assertIn("existing", result)
        launch.assert_not_called()

    def test_dedicated_flags_are_passed_and_endpoint_file_is_left_to_chrome(self):
        self.write_endpoint()
        process = Mock()
        process.poll.return_value = None
        expected = "ws://127.0.0.1:23456/devtools/browser/new-browser"
        with patch.object(isolated_chrome, "find_browser_ws", side_effect=[None, expected]):
            with patch.object(isolated_chrome.subprocess, "Popen", return_value=process) as launch:
                result = isolated_chrome.ensure_browser(initial_url="https://example.com/game")
        self.assertEqual(result, expected)
        command = launch.call_args.args[0]
        self.assertEqual(command[0], str(self.binary))
        self.assertIn(f"--user-data-dir={self.profile}", command)
        self.assertIn("--remote-debugging-port=0", command)
        self.assertIn("--remote-debugging-address=127.0.0.1", command)
        self.assertIn("--disable-sync", command)
        self.assertIn("--no-first-run", command)
        self.assertEqual(command[-1], "https://example.com/game")
        self.assertTrue((self.profile / "DevToolsActivePort").exists())
        process.terminate.assert_not_called()

    def test_busy_existing_browser_can_recover_after_a_forwarded_launch(self):
        self.write_endpoint()
        original = (self.profile / "DevToolsActivePort").read_text()
        expected = "ws://127.0.0.1:12345/devtools/browser/browser-uuid"
        process = Mock()
        process.poll.return_value = 0
        with patch.object(isolated_chrome, "find_browser_ws", side_effect=[None, None, expected]):
            with patch.object(isolated_chrome.subprocess, "Popen", return_value=process):
                self.assertEqual(isolated_chrome.ensure_browser(initial_url="about:blank"), expected)
        self.assertEqual((self.profile / "DevToolsActivePort").read_text(), original)
        process.terminate.assert_not_called()

    def test_failed_process_returns_log_location_and_never_kills_other_browser(self):
        process = Mock()
        process.poll.return_value = 1
        with patch.object(isolated_chrome, "find_browser_ws", return_value=None):
            with patch.object(isolated_chrome.subprocess, "Popen", return_value=process):
                with self.assertRaisesRegex(CDPError, "azp-chrome.log"):
                    isolated_chrome.ensure_browser(initial_url="about:blank")
        process.terminate.assert_not_called()

    def test_startup_timeout_cleans_up_only_the_spawned_process(self):
        process = Mock()
        process.poll.return_value = None
        with patch.object(isolated_chrome, "find_browser_ws", return_value=None):
            with patch.object(isolated_chrome.subprocess, "Popen", return_value=process):
                with self.assertRaisesRegex(CDPError, "did not expose"):
                    isolated_chrome.ensure_browser(initial_url="about:blank", timeout=0.01)
        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=3.0)

    @unittest.skipUnless(sys.platform != "win32", "POSIX fcntl.flock lock test")
    def test_parallel_launch_wait_is_bounded(self):
        import fcntl

        with (self.profile / "azp-launch.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(isolated_chrome.subprocess, "Popen") as launch:
                with self.assertRaisesRegex(CDPError, "Another AZP"):
                    isolated_chrome.ensure_browser(initial_url="about:blank", timeout=0.01)
        launch.assert_not_called()

    def test_invalid_explicit_binary_fails_before_launch(self):
        with patch.dict(os.environ, {"AZP_CHROME_BINARY": str(self.root / "missing")}):
            with self.assertRaisesRegex(CDPError, "executable"):
                isolated_chrome.ensure_browser(initial_url="about:blank")


if __name__ == "__main__":
    unittest.main()
