"""Exercise the macOS CLI with real CDP in a disposable, headless Chrome profile."""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from azp_macos.bridge import BridgeClient

CHROME = Path(os.environ.get(
    "AZP_TEST_CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
))


@unittest.skipUnless(CHROME.is_file(), "Set AZP_TEST_CHROME to a local Chromium executable")
class ChromeIntegration(unittest.TestCase):
    def test_isolated_cloud_session(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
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
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
                        client.shutdown()
                    except RuntimeError:
                        pass
                if bridge is not None:
                    bridge.terminate()
                    bridge.wait(timeout=10)
                browser.terminate()
                browser.wait(timeout=10)
                if test_log is not None:
                    test_log.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
