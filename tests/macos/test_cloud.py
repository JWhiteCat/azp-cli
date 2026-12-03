"""Exercise the macOS CLI with real CDP in a disposable, headless Chrome profile."""
from __future__ import annotations

import contextlib
import errno
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from typing import Iterator
import unittest
from unittest.mock import Mock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from azp_macos import cloud, web_win
from azp_macos.bridge import BRIDGE_PROTOCOL_VERSION, BridgeClient
from azp_macos.cdp_ws import CDPError

ROOT = Path(__file__).resolve().parents[2]
CHROME = Path(os.environ.get(
    "AZP_TEST_CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
))


@contextlib.contextmanager
def _temp_dir() -> Iterator[Path]:
    """Create a temp directory whose cleanup tolerates transient Chrome profile flushes."""
    root = Path(tempfile.mkdtemp(prefix="azp_test_"))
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


def _stop_chrome(proc: subprocess.Popen, timeout: float = 10.0) -> None:
    """Terminate Chrome and drain its POSIX process group so helper processes release profile files."""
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
        deadline = time.monotonic() + 3.0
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


class CloudUnitTests(unittest.TestCase):
    def test_manjuu_preset_aligned_and_mumu_removed(self) -> None:
        self.assertEqual(cloud.URL_PRESETS["manjuu"], "https://azurpromilia.manjuu.com/cloudgame")
        self.assertEqual(cloud.DEFAULT_URL, "https://azurpromilia.manjuu.com/cloudgame")
        self.assertEqual(cloud.resolve_url("manjuu"), "https://azurpromilia.manjuu.com/cloudgame")
        self.assertEqual(cloud.normalize_backend_name("cloud_web"), "cloud")
        self.assertEqual(cloud.normalize_backend_name("pc"), "pc")
        with self.assertRaises(ValueError) as ctx:
            cloud.normalize_backend_name("mumu")
        self.assertNotIn("mumu", str(ctx.exception).lower().replace("'mumu'", ""))

    def test_verified_target_waits_for_empty_and_about_blank_urls(self) -> None:
        client = Mock()
        client.cdp.side_effect = [
            {"targetInfo": {"targetId": "t1", "url": ""}},
            {"targetInfo": {"targetId": "t1", "url": "about:blank"}},
            {"targetInfo": {"targetId": "t1", "url": "https://azurpromilia.manjuu.com/cloudgame/play"}},
        ]
        backend = cloud.CloudBackend(client=client)
        with patch.object(cloud.time, "sleep"):
            info = backend._verified_target("t1", cloud.DEFAULT_URL, wait_for_navigation=True)
        self.assertEqual(info["url"], "https://azurpromilia.manjuu.com/cloudgame/play")
        self.assertEqual(client.cdp.call_count, 3)

    def test_verified_target_rejects_external_url_immediately(self) -> None:
        client = Mock()
        client.cdp.return_value = {"targetInfo": {"targetId": "t1", "url": "https://evil.example/phish"}}
        backend = cloud.CloudBackend(client=client)
        with patch.object(cloud.time, "sleep") as sleep_mock:
            with self.assertRaisesRegex(CDPError, "outside"):
                backend._verified_target("t1", cloud.DEFAULT_URL, wait_for_navigation=True)
        sleep_mock.assert_not_called()
        self.assertEqual(client.cdp.call_count, 1)

    def test_launch_reuses_already_open_unattached_tab_within_base(self) -> None:
        client = Mock()
        initial_health = {
            "ok": True,
            "attached": False,
            "target_id": None,
            "protocol_version": BRIDGE_PROTOCOL_VERSION,
        }
        attached_health = {
            **initial_health,
            "attached": True,
            "target_id": "open-tab",
            "configured_url": cloud.DEFAULT_URL,
        }
        client.health.side_effect = [initial_health, attached_health]
        client.targets.return_value = [
            {"type": "page", "targetId": "other", "url": "https://example.com/"},
            {"type": "page", "targetId": "open-tab", "url": "https://azurpromilia.manjuu.com/cloudgame/play"},
        ]
        client.reattach.return_value = attached_health
        client.cdp.return_value = {
            "targetInfo": {"targetId": "open-tab", "url": "https://azurpromilia.manjuu.com/cloudgame/play"}
        }
        with patch.object(web_win, "resize_chrome_window", return_value={"width": 1280, "height": 720}):
            result = cloud.CloudBackend(client=client).launch()
        self.assertFalse(result["created"])
        self.assertEqual(result["target_id"], "open-tab")
        self.assertEqual(result["url"], "https://azurpromilia.manjuu.com/cloudgame/play")
        cdp_methods = [call.args[0] for call in client.cdp.call_args_list]
        self.assertNotIn("Target.createTarget", cdp_methods)
        client.reattach.assert_called_once_with(target_id="open-tab", configured_url=cloud.DEFAULT_URL)

    def test_launch_failure_cleanup_closes_created_tab_directly_without_reverify(self) -> None:
        client = Mock()
        client.health.return_value = {
            "ok": True,
            "attached": False,
            "target_id": None,
            "protocol_version": BRIDGE_PROTOCOL_VERSION,
        }
        client.targets.return_value = []

        cdp_calls = []

        def fake_cdp(method, params, browser=False):
            cdp_calls.append((method, params, browser))
            if method == "Target.createTarget":
                return {"targetId": "created-tab"}
            if method == "Target.getTargetInfo":
                # Redirected outside configured base URL, causing _verified_target to fail.
                return {"targetInfo": {"targetId": "created-tab", "url": "https://other.example/login"}}
            if method == "Target.closeTarget":
                return {"success": True}
            return {}

        client.cdp.side_effect = fake_cdp
        with self.assertRaisesRegex(CDPError, "outside the configured cloud URL"):
            cloud.CloudBackend(client=client).launch()

        self.assertEqual(
            [m for m, _, _ in cdp_calls],
            ["Target.createTarget", "Target.getTargetInfo", "Target.closeTarget"],
        )
        self.assertEqual(cdp_calls[-1], ("Target.closeTarget", {"targetId": "created-tab"}, True))

    def test_temp_dir_retries_transient_enotempty_on_cleanup(self) -> None:
        real_rmtree = shutil.rmtree
        attempts = 0

        def flaky_rmtree(path, *args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise OSError(errno.ENOTEMPTY, "Directory not empty", str(path))
            return real_rmtree(path, *args, **kwargs)

        with patch.object(shutil, "rmtree", side_effect=flaky_rmtree), patch.object(time, "sleep"):
            with _temp_dir() as root:
                (root / "probe.txt").write_text("ok", encoding="utf-8")
                self.assertTrue(root.exists())
        self.assertEqual(attempts, 3)
        self.assertFalse(root.exists())


@unittest.skipUnless(CHROME.is_file(), "Set AZP_TEST_CHROME to a local Chromium executable")
class ChromeIntegration(unittest.TestCase):
    def test_isolated_cloud_session(self) -> None:
        with _temp_dir() as root:
            profile = root / "profile"
            fixture = root / "game.html"
            fixture.write_text("""
                <style>body{margin:0} canvas{width:640px;height:360px}</style>
                <canvas id="WelinkGameVideo" width="1280" height="720"></canvas>
                <input id="text"><button onclick="window.clicked=true">Test lobby</button>
                <script>
                window.keys=[];window.shift=[];
                for (const type of ['keydown','keyup'])
                    addEventListener(type,e=>{keys.push(e.type+':'+e.code);window.shift.push(e.shiftKey)});
                const canvas=document.querySelector('canvas');
                const ctx=canvas.getContext('2d');
                ctx.fillStyle='#116633';ctx.fillRect(0,0,1280,720);
                canvas.onmousedown=e=>window.point=[e.offsetX,e.offsetY];
                </script>
            """, encoding="utf-8")
            browser = subprocess.Popen([
                str(CHROME), "--headless=new", "--no-first-run", "--no-default-browser-check",
                "--disable-background-networking", "--disable-extensions",
                "--remote-debugging-port=0", f"--user-data-dir={profile}", "about:blank",
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=(os.name != "nt"))
            bridge = None
            client = None
            test_log = None
            try:
                deadline = time.monotonic() + 15
                port_file = profile / "DevToolsActivePort"
                while not port_file.exists() and time.monotonic() < deadline:
                    self.assertIsNone(browser.poll(), "Chrome exited during startup")
                    time.sleep(0.05)
                port, endpoint = port_file.read_text().splitlines()[:2]
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    bridge_port = sock.getsockname()[1]
                client = BridgeClient(port=bridge_port)
                ws_url = f"ws://127.0.0.1:{port}{endpoint}"
                # Start the old protocol on an isolated port to exercise the normal upgrade path.
                bridge = subprocess.Popen([
                    sys.executable, "-c", "import sys; from pathlib import Path; import azp_macos.bridge as b; "
                    "b.BRIDGE_PROTOCOL_VERSION=1; "
                    "b.run_bridge_server(port=int(sys.argv[1]), ws_url=sys.argv[2], "
                    "url_match='test-game', pid_file=Path(sys.argv[3]))",
                    str(bridge_port), ws_url, str(root / "bridge.pid")
                ], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

                def cli(*args):
                    result = subprocess.run([
                        sys.executable, str(ROOT / "azp.py"), "--bridge-port", str(bridge_port),
                        "--backend", "cloud_web", "--browser", "existing", *args
                    ], cwd=ROOT, text=True, capture_output=True, timeout=25)
                    self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
                    return json.loads(result.stdout)

                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    try:
                        if client.health()["ok"]:
                            break
                    except RuntimeError:
                        time.sleep(0.05)
                self.assertFalse(client.health()["attached"])
                blank = next(t["targetId"] for t in client.targets() if t["url"] == "about:blank")
                upgraded = cli("bridge", "start")
                test_log = Path(upgraded["log"])
                self.assertTrue(upgraded["started"])
                self.assertNotEqual(upgraded["pid"], bridge.pid)
                self.assertEqual(upgraded["ws_url"], ws_url)
                launch_args = ("cloud", "launch", "--url", fixture.as_uri(), "--width", "960", "--height", "540")
                first = cli(*launch_args)
                self.assertTrue(first["attached"])
                self.assertFalse(cli(*launch_args)["created"])
                self.assertEqual(cli("status")["web"]["canvas"]["width"], 1280)
                self.assertEqual(cli("cloud", "status")["target_id"], first["target_id"])
                snap = root / "screen.jpg"
                cli("bg-snap", "--out", str(snap), "--scale", "0.5")
                with Image.open(snap) as img:
                    self.assertEqual(img.size, (640, 360))
                    self.assertGreater(img.getpixel((300, 200))[1], 90)
                cropped = cli("snap", "--out", str(snap), "--roi", "10", "15", "90", "60")
                self.assertEqual(cropped["saved_size"], [80, 45])
                with Image.open(snap) as img:
                    self.assertEqual(img.size, (80, 45))
                cli("click", "960", "540")
                self.assertEqual(client.eval("window.point"), [320, 180])
                cli("hold", "shift", "w", "--sec", "0.03")
                self.assertEqual(client.eval("window.keys"), ["keydown:ShiftLeft", "keydown:KeyW",
                                                             "keyup:KeyW", "keyup:ShiftLeft"])
                self.assertEqual(client.eval("window.shift"), [True, True, True, False])
                client.eval("document.getElementById('text').focus()")
                cli("type", "蓝色星原")
                self.assertEqual(client.eval("document.getElementById('text').value"), "蓝色星原")
                self.assertTrue(cli("click-text", "Test lobby")["clicked"])
                self.assertTrue(client.eval("window.clicked"))
                self.assertTrue(cli("cloud", "close")["closed"])
                self.assertIn(blank, [t["targetId"] for t in client.targets()])
            finally:
                if client is not None:
                    try:
                        client.cdp("Browser.close", browser=True)
                    except (CDPError, RuntimeError):
                        pass
                    try:
                        client.shutdown()
                    except RuntimeError:
                        pass
                if bridge is not None:
                    bridge.terminate()
                    bridge.wait(timeout=10)
                if browser.poll() is None:
                    try:
                        browser.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        pass
                _stop_chrome(browser)
                if test_log is not None:
                    test_log.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
