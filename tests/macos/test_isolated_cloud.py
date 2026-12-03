"""Verify automatic CDP reconnect and profile persistence with disposable Chrome processes."""
from __future__ import annotations

import contextlib
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Iterator
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from azp_macos.bridge import BridgeClient, BridgeHTTPServer
from azp_macos.cdp_ws import CDPConnection, CDPError

ROOT = Path(__file__).resolve().parents[2]
CHROME = Path(os.environ.get(
    "AZP_TEST_CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
))

PAGE = b"""<!doctype html><title>AZP isolated session test</title>
<style>body{margin:0}canvas{width:640px;height:360px}</style>
<canvas id="WelinkGameVideo" width="1280" height="720"></canvas>
<script>
const ctx=document.querySelector('canvas').getContext('2d');
ctx.fillStyle='#226633';ctx.fillRect(0,0,1280,720);
</script>"""


class FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *args):
        pass


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextlib.contextmanager
def _temp_dir() -> Iterator[Path]:
    """Create a temp directory whose cleanup tolerates transient Chrome profile flushes."""
    root = Path(tempfile.mkdtemp(prefix="azp_isolated_test_"))
    try:
        yield root
    finally:
        deadline = time.monotonic() + 5.0
        while root.exists():
            try:
                shutil.rmtree(root)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    shutil.rmtree(root, ignore_errors=True)
                    break
                time.sleep(0.05)


def _drain_process_group(pgid: int, timeout: float = 3.0) -> None:
    if os.name == "nt":
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.05)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _stop_chrome(proc: subprocess.Popen, timeout: float = 10.0) -> None:
    pgid = proc.pid if os.name != "nt" else None
    if proc.poll() is None:
        if pgid is not None:
            try:
                os.killpg(pgid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                proc.terminate()
        else:
            proc.terminate()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if pgid is not None:
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    proc.kill()
            else:
                proc.kill()
            proc.wait(timeout=5.0)
    if pgid is not None:
        _drain_process_group(pgid)


def wait_for(predicate, timeout=15):
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        try:
            result = predicate()
            if result:
                return result
        except (OSError, RuntimeError, KeyError, ValueError) as exc:
            last_error = exc
        time.sleep(0.05)
    raise AssertionError(f"Chrome test condition timed out: {last_error}")


def direct_browser(profile: Path) -> CDPConnection:
    port_file = profile / "DevToolsActivePort"
    def endpoint():
        lines = port_file.read_text().splitlines()
        return f"ws://127.0.0.1:{lines[0]}{lines[1]}"
    return CDPConnection(wait_for(endpoint))


def attach_page(connection: CDPConnection, url: str) -> str:
    def matching_target():
        targets = connection.call("Target.getTargets")["targetInfos"]
        return next((item for item in targets if item.get("type") == "page" and item.get("url") == url), None)
    target = wait_for(matching_target)
    session = connection.call("Target.attachToTarget", {"targetId": target["targetId"], "flatten": True})["sessionId"]
    wait_for(lambda: evaluate(connection, session,
                             f"location.href === {json.dumps(url)} && document.readyState === 'complete'"))
    return session


def evaluate(connection: CDPConnection, session: str, expression: str):
    result = connection.call("Runtime.evaluate", {"expression": expression, "returnByValue": True}, session_id=session)
    if "exceptionDetails" in result:
        raise AssertionError(result["exceptionDetails"])
    return result.get("result", {}).get("value")


@unittest.skipUnless(sys.platform != "win32", "POSIX executable wrapper and macOS isolated Chrome integration")
@unittest.skipUnless(CHROME.is_file(), "Set AZP_TEST_CHROME to a local Chromium executable")
class IsolatedCloudIntegration(unittest.TestCase):
    def test_dedicated_profile_survives_bridge_and_browser_restarts(self):
        with _temp_dir() as root:
            other_profile = root / "other-profile"
            dedicated_profile = root / "azp-profile"
            server = BridgeHTTPServer(("127.0.0.1", 0), FixtureHandler)
            server_thread = threading.Thread(target=server.serve_forever, daemon=True)
            server_thread.start()
            url = f"http://127.0.0.1:{server.server_port}/game"
            other_url = url + "?unrelated=1"
            other = subprocess.Popen([
                str(CHROME), "--headless=new", "--no-first-run", "--no-default-browser-check",
                "--disable-background-networking", "--disable-extensions", "--remote-debugging-port=0",
                f"--user-data-dir={other_profile}", other_url,
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=(os.name != "nt"))
            other_connection = None
            owned_endpoint = None
            owned_pid = None
            bridge_port = free_port()
            client = BridgeClient(port=bridge_port)
            log_path = Path(tempfile.gettempdir()) / f"azp_cdp_bridge_{bridge_port}.log"
            wrapper = root / "chrome-headless"
            wrapper.write_text(
                f"#!{sys.executable}\nimport os,sys\n"
                f"os.execv({str(CHROME)!r}, [{str(CHROME)!r}, '--headless=new', "
                "'--disable-background-networking', '--disable-extensions', *sys.argv[1:]])\n",
                encoding="utf-8",
            )
            wrapper.chmod(0o755)
            env = {**os.environ, "AZP_CHROME_BINARY": str(wrapper),
                   "AZP_CHROME_USER_DATA_DIR": str(dedicated_profile)}
            env.pop("AZP_BROWSER", None)

            def cli(*args):
                result = subprocess.run([
                    sys.executable, str(ROOT / "azp.py"), "--bridge-port", str(bridge_port),
                    "--cloud-url", url, *args,
                ], cwd=ROOT, env=env, capture_output=True, text=True, timeout=35)
                self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
                return json.loads(result.stdout)

            def stop_bridge():
                cli("bridge", "stop")
                def stopped():
                    try:
                        client.health()
                    except CDPError:
                        return True
                    return False
                wait_for(stopped)

            try:
                other_connection = direct_browser(other_profile)
                other_session = attach_page(other_connection, other_url)
                evaluate(other_connection, other_session,
                         "localStorage.setItem('session','unrelated'); document.cookie='session=unrelated; Path=/; Max-Age=3600'")

                launched = cli("cloud", "launch")
                self.assertTrue(launched["attached"])
                first_health = client.health()
                first_endpoint = first_health["ws_url"]
                first_target = first_health["target_id"]
                dedicated_port, dedicated_path = (dedicated_profile / "DevToolsActivePort").read_text().splitlines()[:2]
                self.assertEqual(first_endpoint, f"ws://127.0.0.1:{dedicated_port}{dedicated_path}")
                owned_endpoint = first_endpoint
                owned_pid = next(int(p["id"]) for p in client.cdp("SystemInfo.getProcessInfo", browser=True)["processInfo"]
                                 if p["type"] == "browser")
                other_port, other_path = (other_profile / "DevToolsActivePort").read_text().splitlines()[:2]
                self.assertNotEqual(first_endpoint, f"ws://127.0.0.1:{other_port}{other_path}")
                wait_for(lambda: client.eval(f"location.href === {json.dumps(url)} && document.readyState === 'complete'"))
                self.assertEqual(client.eval("localStorage.getItem('session')"), None)
                self.assertNotIn("session=unrelated", client.eval("document.cookie"))
                client.eval("localStorage.setItem('session','dedicated'); document.cookie='session=dedicated; Path=/; Max-Age=3600'")
                self.assertFalse(cli("cloud", "launch")["created"])
                self.assertEqual(client.health()["target_id"], first_target)

                stop_bridge()
                cli("bridge", "start", "--url-match", url)
                self.assertEqual(client.health()["ws_url"], first_endpoint)
                self.assertEqual(client.health()["target_id"], first_target)
                self.assertEqual(client.eval("localStorage.getItem('session')"), "dedicated")
                self.assertIn("session=dedicated", client.eval("document.cookie"))

                try:
                    client.cdp("Browser.close", browser=True)
                except CDPError:
                    pass
                def browser_stopped():
                    try:
                        return not client.health().get("ok")
                    except CDPError:
                        return True
                wait_for(browser_stopped)
                stop_bridge()
                cli("cloud", "launch")
                restarted_endpoint = client.health()["ws_url"]
                dedicated_port, dedicated_path = (dedicated_profile / "DevToolsActivePort").read_text().splitlines()[:2]
                self.assertEqual(restarted_endpoint, f"ws://127.0.0.1:{dedicated_port}{dedicated_path}")
                owned_endpoint = restarted_endpoint
                owned_pid = next(int(p["id"]) for p in client.cdp("SystemInfo.getProcessInfo", browser=True)["processInfo"]
                                 if p["type"] == "browser")
                self.assertNotEqual(restarted_endpoint, first_endpoint)
                wait_for(lambda: client.eval(f"location.href === {json.dumps(url)} && document.readyState === 'complete'"))
                self.assertEqual(client.eval("localStorage.getItem('session')"), "dedicated")
                self.assertIn("session=dedicated", client.eval("document.cookie"))

                self.assertEqual(evaluate(other_connection, other_session, "localStorage.getItem('session')"), "unrelated")
                self.assertIn("session=unrelated", evaluate(other_connection, other_session, "document.cookie"))
                self.assertEqual(evaluate(other_connection, other_session, "location.href"), other_url)
                self.assertTrue(cli("cloud", "close")["closed"])
                self.assertIsNone(other.poll())
            finally:
                if owned_endpoint is not None:
                    try:
                        if client.health().get("ws_url") == owned_endpoint:
                            client.cdp("Browser.close", browser=True)
                    except CDPError:
                        pass
                try:
                    client.shutdown()
                except CDPError:
                    pass
                if other_connection is not None:
                    other_connection.close()
                _stop_chrome(other)
                server.shutdown()
                server.server_close()
                server_thread.join(timeout=5)
                log_path.unlink(missing_ok=True)
                if owned_pid is not None:
                    def owned_browser_exited():
                        try:
                            os.kill(owned_pid, 0)
                        except ProcessLookupError:
                            return True
                        return False
                    wait_for(owned_browser_exited)
                    _drain_process_group(owned_pid)


if __name__ == "__main__":
    unittest.main()
