"""Daemon provenance, security hardening, loopback enforcement, and BridgeState concurrency tests."""
from __future__ import annotations

from contextlib import ExitStack, redirect_stdout
import http.client
from io import StringIO
import json
import os
from pathlib import Path
import socket
import stat
import sys
import tempfile
import threading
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
        with tempfile.TemporaryDirectory() as tmpdir, ExitStack() as stack:
            run_dir = Path(tmpdir) / "run"
            stack.enter_context(patch.dict(os.environ, {bridge.BRIDGE_RUN_DIR_ENV: str(run_dir)}))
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
        for host in ("0.0.0.0", "::", "192.168.1.2", "example.com"):
            with self.subTest(host=host), patch.object(isolated_chrome, "find_browser_ws") as find:
                with self.assertRaisesRegex(CDPError, "loopback"):
                    bridge.run_bridge_server(host=host, browser_mode="isolated", ws_url=WS)
                find.assert_not_called()

    def test_existing_mode_refuses_nonloopback_http_listener(self):
        for host in ("0.0.0.0", "::", "192.168.1.2", "example.com"):
            with self.subTest(host=host), patch.object(bridge, "discover_browser_ws_url") as discover:
                with self.assertRaisesRegex(CDPError, "loopback"):
                    bridge.run_bridge_server(host=host, browser_mode="existing", ws_url=WS)
                discover.assert_not_called()

    def test_discover_browser_ws_url_never_uses_cwd_when_localappdata_unset(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cwd_port_file = Path(tmpdir) / "Google" / "Chrome" / "User Data" / "DevToolsActivePort"
            cwd_port_file.parent.mkdir(parents=True)
            cwd_port_file.write_text("9999\n/devtools/browser/evil-cwd\n", encoding="utf-8")
            prev_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                with patch.dict(os.environ, {"LOCALAPPDATA": ""}):
                    paths = bridge._build_chrome_devtools_port_paths()
                    self.assertTrue(all(p.is_absolute() for p in paths))
                    self.assertFalse(any(p.resolve() == cwd_port_file.resolve() for p in paths))
                    with patch.object(bridge, "CHROME_DEVTOOLS_PORT_PATHS", paths):
                        with patch.object(bridge.Path, "is_file", return_value=False):
                            opener = Mock()
                            opener.open.side_effect = OSError("refused")
                            with patch.object(bridge.urllib.request, "build_opener", return_value=opener):
                                with self.assertRaises(CDPError):
                                    bridge.discover_browser_ws_url(port=9222)
            finally:
                os.chdir(prev_cwd)

    def test_token_file_created_with_private_mode_and_cleaned_up_on_shutdown(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            run_dir = Path(tmpdir) / "run"
            pid_file = Path(tmpdir) / "bridge.pid"
            token_file = run_dir / "bridge_19222.token"
            observed = {}

            class FakeServer:
                allow_reuse_address = True

                def __init__(self, addr, handler_cls):
                    self.server_port = addr[1]

                def serve_forever(self):
                    observed["exists_while_serving"] = token_file.is_file()
                    observed["token_content"] = token_file.read_text(encoding="utf-8").strip()
                    if os.name == "posix":
                        observed["dir_mode"] = stat.S_IMODE(run_dir.stat().st_mode)
                        observed["file_mode"] = stat.S_IMODE(token_file.stat().st_mode)

                def server_close(self):
                    observed["closed"] = True

            with ExitStack() as stack:
                stack.enter_context(patch.dict(os.environ, {bridge.BRIDGE_RUN_DIR_ENV: str(run_dir)}))
                stack.enter_context(patch.object(bridge, "discover_browser_ws_url", return_value=WS))
                stack.enter_context(patch.object(bridge, "BridgeState"))
                stack.enter_context(patch.object(bridge, "ThreadingHTTPServer", FakeServer))
                stack.enter_context(patch.object(bridge.signal, "signal"))
                stack.enter_context(redirect_stdout(StringIO()))
                bridge.run_bridge_server(ws_url=WS, pid_file=pid_file)

            self.assertTrue(observed.get("exists_while_serving"))
            self.assertGreaterEqual(len(observed.get("token_content", "")), 32)
            self.assertTrue(observed.get("closed"))
            self.assertFalse(token_file.exists())
            self.assertFalse(pid_file.exists())
            if os.name == "posix":
                self.assertEqual(observed["dir_mode"], 0o700)
                self.assertEqual(observed["file_mode"], 0o600)

    def test_cleanup_token_file_preserves_rotated_newer_token(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            token_file = Path(tmpdir) / "bridge_19223.token"
            bridge._write_token_file(token_file, "new-token-value")
            bridge._cleanup_token_file(token_file, "old-token-value")
            self.assertTrue(token_file.exists())
            self.assertEqual(token_file.read_text(encoding="utf-8").strip(), "new-token-value")
            bridge._cleanup_token_file(token_file, "new-token-value")
            self.assertFalse(token_file.exists())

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


class BridgeSecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.token = "secret-test-token-12345"
        self.token_file = Path(self.tmpdir.name) / "bridge.token"
        bridge._write_token_file(self.token_file, self.token)

        self.state = Mock()
        self.state.health.return_value = {"ok": True, "attached": True, "protocol_version": bridge.BRIDGE_PROTOCOL_VERSION}
        self.state.list_targets.return_value = [{"targetId": "t1", "url": "https://azurpromilia.manjuu.com/cloudgame"}]
        self.state.eval_js.return_value = 42
        self.state.call_cdp.return_value = {"done": True}
        self.state.release_inputs.return_value = {"ok": True, "released": 0, "errors": []}
        self.state.attach_matching_target.return_value = {"attached": True}

        self.server_ref = [None]
        handler_cls = bridge.make_bridge_handler(
            self.state, self.token, server_ref=self.server_ref, max_body_bytes=256,
        )
        self.httpd = bridge.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.server_ref[0] = self.httpd
        self.port = self.httpd.server_port
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def _raw_request(self, method: str, path: str, headers: dict, body: bytes = b""):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for key, value in headers.items():
                conn.putheader(key, value)
            conn.endheaders(body)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw)
        finally:
            conn.close()

    def test_host_header_validator_rules(self):
        for valid in ("127.0.0.1", "127.0.0.1:19223", "localhost", "LOCALHOST:19222", "[::1]", "[::1]:19223"):
            with self.subTest(valid=valid):
                self.assertTrue(bridge._is_valid_loopback_host_header(valid))
        for invalid in (
            None, "", "evil.com", "evil.com:19223", "localhost.evil.com:19223",
            "127.0.0.1.evil.com", "0.0.0.0:19223", "[::]:19223", "::1:19223",
            "127.0.0.1:99999", "127.0.0.1:abc", "127.0.0.1:", "127.0.0.1@evil.com",
        ):
            with self.subTest(invalid=invalid):
                self.assertFalse(bridge._is_valid_loopback_host_header(invalid))

    def test_missing_or_wrong_token_rejected_with_401(self):
        status, _ = self._raw_request("GET", "/health", {"Host": f"127.0.0.1:{self.port}"})
        self.assertEqual(status, 401)
        status, _ = self._raw_request(
            "GET", "/health", {"Host": f"127.0.0.1:{self.port}", bridge.BRIDGE_TOKEN_HEADER: "wrong"},
        )
        self.assertEqual(status, 401)
        body = json.dumps({"expr": "1+1"}).encode("utf-8")
        status, _ = self._raw_request(
            "POST", "/eval",
            {"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json", "Content-Length": str(len(body))},
            body,
        )
        self.assertEqual(status, 401)
        self.state.eval_js.assert_not_called()

    def test_origin_header_rejected_with_403_even_with_valid_token(self):
        for origin in ("https://evil.example", "null", f"http://127.0.0.1:{self.port}"):
            with self.subTest(origin=origin):
                body = b"{}"
                status, _ = self._raw_request(
                    "POST", "/release-inputs",
                    {
                        "Host": f"127.0.0.1:{self.port}",
                        "Origin": origin,
                        bridge.BRIDGE_TOKEN_HEADER: self.token,
                        "Content-Type": "application/json",
                        "Content-Length": str(len(body)),
                    },
                    body,
                )
                self.assertEqual(status, 403)
        self.state.release_inputs.assert_not_called()

    def test_non_loopback_host_header_rejected_with_403(self):
        for host in (f"evil.example:{self.port}", f"localhost.evil.example:{self.port}", f"0.0.0.0:{self.port}"):
            with self.subTest(host=host):
                status, _ = self._raw_request(
                    "GET", "/health", {"Host": host, bridge.BRIDGE_TOKEN_HEADER: self.token},
                )
                self.assertEqual(status, 403)

    def test_valid_localhost_host_header_allowed(self):
        status, data = self._raw_request(
            "GET", "/health", {"Host": f"localhost:{self.port}", bridge.BRIDGE_TOKEN_HEADER: self.token},
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])

    def test_post_requires_json_content_type(self):
        body = json.dumps({"expr": "1+1"}).encode("utf-8")
        for bad_ct in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data", "application/json-evil", None):
            with self.subTest(content_type=bad_ct):
                headers = {
                    "Host": f"127.0.0.1:{self.port}",
                    bridge.BRIDGE_TOKEN_HEADER: self.token,
                    "Content-Length": str(len(body)),
                }
                if bad_ct is not None:
                    headers["Content-Type"] = bad_ct
                status, _ = self._raw_request("POST", "/eval", headers, body)
                self.assertEqual(status, 415)
        self.state.eval_js.assert_not_called()

        # Case-insensitive application/json with parameters must succeed.
        status, data = self._raw_request(
            "POST", "/eval",
            {
                "Host": f"127.0.0.1:{self.port}",
                bridge.BRIDGE_TOKEN_HEADER: self.token,
                "Content-Type": "APPLICATION/JSON; charset=utf-8",
                "Content-Length": str(len(body)),
            },
            body,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["value"], 42)

    def test_content_length_validation_and_size_limit(self):
        base_headers = {
            "Host": f"127.0.0.1:{self.port}",
            bridge.BRIDGE_TOKEN_HEADER: self.token,
            "Content-Type": "application/json",
        }
        # Negative and non-numeric Content-Length -> 400
        for bad_len in ("-1", "abc", "+5"):
            with self.subTest(content_length=bad_len):
                status, _ = self._raw_request("POST", "/eval", {**base_headers, "Content-Length": bad_len})
                self.assertEqual(status, 400)

        # Oversized Content-Length (> 256 byte cap in setUp) -> 413
        status, _ = self._raw_request("POST", "/eval", {**base_headers, "Content-Length": "1024"})
        self.assertEqual(status, 413)

        # Malformed JSON and non-object JSON -> 400
        for bad_body in (b"{not-json", b"[1, 2, 3]"):
            with self.subTest(body=bad_body):
                status, _ = self._raw_request(
                    "POST", "/eval", {**base_headers, "Content-Length": str(len(bad_body))}, bad_body,
                )
                self.assertEqual(status, 400)

        # Duplicate Content-Length via raw socket -> 400
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            raw_req = (
                f"POST /eval HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.port}\r\n"
                f"{bridge.BRIDGE_TOKEN_HEADER}: {self.token}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: 2\r\n"
                f"Content-Length: 2\r\n"
                f"Connection: close\r\n\r\n{{}}"
            ).encode("ascii")
            sock.sendall(raw_req)
            resp = sock.recv(4096).decode("utf-8", errors="replace")
        self.assertTrue(resp.startswith("HTTP/1.0 400 "), resp)

    def test_bridge_client_authenticates_via_token_file_explicit_and_env(self):
        # 1. Token file authentication (default path for normal CLI callers)
        client = bridge.BridgeClient(port=self.port, token_file=self.token_file)
        self.assertTrue(client.health()["ok"])
        self.assertEqual(client.eval("6*7"), 42)
        self.assertTrue(client._req("POST", "/release-inputs", body=None)["ok"])

        # 2. Explicit token override
        explicit = bridge.BridgeClient(port=self.port, token=self.token, token_file=Path(self.tmpdir.name) / "missing")
        self.assertTrue(explicit.health()["ok"])

        # 3. Environment variable override
        with patch.dict(os.environ, {bridge.BRIDGE_TOKEN_ENV: self.token}):
            env_client = bridge.BridgeClient(port=self.port, token_file=Path(self.tmpdir.name) / "missing")
            self.assertTrue(env_client.health()["ok"])

        # 4. Bad token raises CDPError
        bad_client = bridge.BridgeClient(port=self.port, token="bad-token")
        with self.assertRaisesRegex(CDPError, bridge.BRIDGE_TOKEN_HEADER):
            bad_client.health()

        # 5. Dynamic token file reload picks up rotated tokens after bridge restart
        new_token = "rotated-secret-token-67890"
        bridge._write_token_file(self.token_file, new_token)
        with self.assertRaisesRegex(CDPError, bridge.BRIDGE_TOKEN_HEADER):
            client.health()
        bridge._write_token_file(self.token_file, self.token)
        self.assertTrue(client.health()["ok"])

    def test_bridge_http_server_bind_skips_reverse_dns(self):
        with patch.object(socket, "getfqdn", side_effect=AssertionError("reverse DNS must not run")):
            srv = bridge.BridgeHTTPServer(("127.0.0.1", 0), bridge.make_bridge_handler(self.state, self.token))
            try:
                self.assertEqual(srv.server_name, "127.0.0.1")
                self.assertGreater(srv.server_port, 0)
            finally:
                srv.server_close()


class _FakeConcurrentCDP:
    alive = True
    last_error = None

    def __init__(self, *args, **kwargs):
        self._lock = threading.Lock()
        self._session_seq = 0
        self.callback = None
        self.on_input_call = None
        self.targets = [
            {"type": "page", "targetId": "game", "url": "https://azurpromilia.manjuu.com/cloudgame"},
            {"type": "page", "targetId": "other", "url": "https://example.com/"},
        ]

    def add_event_listener(self, cb):
        self.callback = cb

    def call(self, method, params=None, session_id=None, timeout=15.0):
        if method == "Target.getTargets":
            return {"targetInfos": list(self.targets)}
        if method == "Target.attachToTarget":
            with self._lock:
                self._session_seq += 1
                return {"sessionId": f"s-{self._session_seq}"}
        if method == "Target.getTargetInfo":
            return {"targetInfo": next(t for t in self.targets if t["targetId"] == params["targetId"])}
        if method in ("Input.dispatchKeyEvent", "Input.dispatchMouseEvent") and self.on_input_call is not None:
            return self.on_input_call(method, params, session_id)
        return {}


class BridgeStateConcurrencyTests(unittest.TestCase):
    def test_detach_between_ensure_attached_and_input_lock_leaves_no_phantom_keys(self):
        with patch.object(bridge, "CDPConnection", _FakeConcurrentCDP):
            state = bridge.BridgeState(WS)
        self.assertEqual(state.session_id, "s-1")

        # Simulate detach arriving right after ensure_attached() returns "s-1"
        # and before call_cdp acquires _input_lock. Also make the tab disappear
        # so reattach fails instead of attaching to a new tab.
        original_ensure = state.ensure_attached
        detach_triggered = False

        def detaching_ensure():
            nonlocal detach_triggered
            sid = original_ensure()
            if not detach_triggered:
                detach_triggered = True
                state.conn.targets = []
                state._on_cdp_event({"method": "Target.detachedFromTarget", "params": {"sessionId": sid}})
            return sid

        with patch.object(state, "ensure_attached", side_effect=detaching_ensure):
            with self.assertRaises(CDPError):
                state.call_cdp("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "w", "code": "KeyW"})

        self.assertEqual(state.health()["held_keys"], [])
        self.assertEqual(state.health()["held_buttons"], [])

    def test_detach_during_inflight_input_call_does_not_deadlock_and_clears_state(self):
        with patch.object(bridge, "CDPConnection", _FakeConcurrentCDP):
            state = bridge.BridgeState(WS)

        entered_call = threading.Event()
        detach_done = threading.Event()

        def blocking_input_call(method, params, session_id):
            entered_call.set()
            # Wait for the CDP reader thread to process detachedFromTarget while
            # this thread is inside conn.call() (holding _input_lock).
            if not detach_done.wait(timeout=2.0):
                raise AssertionError("Deadlock: _on_cdp_event blocked on input call lock")
            raise CDPError("Session closed")

        state.conn.on_input_call = blocking_input_call

        def reader_thread():
            self.assertTrue(entered_call.wait(timeout=2.0))
            state._on_cdp_event({"method": "Target.detachedFromTarget", "params": {"sessionId": "s-1"}})
            detach_done.set()

        t = threading.Thread(target=reader_thread, daemon=True)
        t.start()
        with self.assertRaisesRegex(CDPError, "Session closed"):
            state.call_cdp("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "w", "code": "KeyW"})
        t.join(timeout=2.0)
        self.assertTrue(detach_done.is_set())
        self.assertIsNone(state.session_id)
        self.assertEqual(state.health()["held_keys"], [])

    def test_concurrent_input_health_reattach_and_detach_stress(self):
        with patch.object(bridge, "CDPConnection", _FakeConcurrentCDP):
            state = bridge.BridgeState(WS)

        errors = []
        stop = threading.Event()

        def input_worker():
            i = 0
            while not stop.is_set():
                code = f"Key{i % 5}"
                try:
                    state.call_cdp("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "w", "code": code})
                    state.call_cdp("Input.dispatchKeyEvent", {"type": "keyUp", "key": "w", "code": code})
                except CDPError:
                    pass
                except Exception as exc:
                    errors.append(exc)
                i += 1

        def health_worker():
            while not stop.is_set():
                try:
                    h = state.health()
                    self.assertIsInstance(h["held_keys"], list)
                    self.assertIsInstance(h["held_buttons"], list)
                except Exception as exc:
                    errors.append(exc)

        def detach_worker():
            while not stop.is_set():
                try:
                    sid = state.health()["session_id"]
                    if sid:
                        state._on_cdp_event({"method": "Target.detachedFromTarget", "params": {"sessionId": sid}})
                    state.release_inputs()
                    state.attach_matching_target(target_id="game")
                except Exception as exc:
                    errors.append(exc)

        threads = [
            threading.Thread(target=input_worker, daemon=True),
            threading.Thread(target=health_worker, daemon=True),
            threading.Thread(target=detach_worker, daemon=True),
        ]
        for t in threads:
            t.start()
        stop.wait(0.25)
        stop.set()
        for t in threads:
            t.join(timeout=3.0)
            self.assertFalse(t.is_alive(), "Worker thread deadlocked")
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
