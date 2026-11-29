"""Persistent local CDP bridge for AZP's isolated or existing Chrome sessions."""

from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from .cdp_ws import CDPConnection, CDPError

DEFAULT_BRIDGE_HOST = "127.0.0.1"
EXISTING_BRIDGE_PORT = 19222
DEFAULT_BRIDGE_PORT = 19223
DEFAULT_URL_MATCH = "azurpromilia.manjuu.com/cloudgame"
DEFAULT_PID_FILE = Path("/tmp/azp_cdp_bridge.pid")
BRIDGE_PROTOCOL_VERSION = 4
CDP_MODIFIERS = {"Alt": 1, "Control": 2, "Meta": 4, "Shift": 8}

CHROME_DEVTOOLS_PORT_PATHS = [
    Path.home() / "Library/Application Support/Google/Chrome/DevToolsActivePort",
    Path.home() / "Library/Application Support/Google/Chrome Canary/DevToolsActivePort",
    Path.home() / "Library/Application Support/Chromium/DevToolsActivePort",
    Path.home() / ".config/google-chrome/DevToolsActivePort",
    Path.home() / ".config/chromium/DevToolsActivePort",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/User Data/DevToolsActivePort",
]


def url_within_base(candidate: str, base: str) -> bool:
    """Match a cloud URL and redirects within its configured origin and path."""
    actual = urlsplit(candidate)
    configured = urlsplit(base)
    if actual.scheme != configured.scheme or actual.netloc.lower() != configured.netloc.lower():
        return False
    if configured.scheme not in ("http", "https", "file"):
        return False
    prefix = configured.path.rstrip("/")
    if configured.scheme == "file":
        return actual.path == configured.path
    return actual.path.rstrip("/") == prefix or actual.path.startswith(prefix + "/")


def discover_browser_ws_url(explicit_ws: Optional[str] = None, port: int = 9222) -> str:
    """Resolve Chrome's browser-level WebSocket debugger URL."""
    if explicit_ws:
        return explicit_ws

    # 1. Prefer DevToolsActivePort (written by chrome://inspect/#remote-debugging)
    for path in CHROME_DEVTOOLS_PORT_PATHS:
        if path.is_file():
            lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if len(lines) >= 2 and lines[0].isdigit():
                return f"ws://127.0.0.1:{lines[0]}{lines[1]}"

    # 2. Fallback to standard /json/version endpoint (when launched with --remote-debugging-port)
    url = f"http://127.0.0.1:{port}/json/version"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=3.0) as resp:
            info = json.loads(resp.read().decode("utf-8"))
        ws_url = info.get("webSocketDebuggerUrl")
        if ws_url:
            return ws_url
    except Exception as exc:
        raise CDPError(
            f"Cannot find Chrome DevTools endpoint. Enable chrome://inspect/#remote-debugging "
            f"in Chrome (or launch with --remote-debugging-port={port}). Detail: {exc}"
        ) from exc

    raise CDPError(f"No webSocketDebuggerUrl returned by {url}")


class BridgeState:
    """Manages the persistent browser WebSocket and attached cloud-game tab session."""

    def __init__(
        self, ws_url: str, url_match: str = DEFAULT_URL_MATCH,
        browser_mode: str = "existing", browser_profile: Optional[str] = None,
    ) -> None:
        if browser_mode not in ("isolated", "existing"):
            raise ValueError("Browser mode must be isolated or existing.")
        self.url_match = url_match
        self.ws_url = ws_url
        self.browser_mode = browser_mode
        self.browser_profile = browser_profile
        self._lock = threading.Lock()
        self._input_lock = threading.RLock()
        self._pressed_keys: Dict[str, Dict[str, Any]] = {}
        self._pressed_buttons: Dict[str, Dict[str, Any]] = {}
        self.conn = CDPConnection(ws_url, timeout=300.0)
        self.target_id: Optional[str] = None
        self.session_id: Optional[str] = None
        self.target_url: Optional[str] = None
        self.target_title: Optional[str] = None
        self.configured_url: Optional[str] = None
        self.started_at = time.time()

        self.conn.add_event_listener(self._on_cdp_event)
        self.attach_matching_target(url_match)

    def _on_cdp_event(self, msg: Dict[str, Any]) -> None:
        method = msg.get("method")
        if method == "Target.detachedFromTarget":
            params = msg.get("params", {})
            if params.get("sessionId") == self.session_id:
                self.session_id = None
                self._pressed_keys.clear()
                self._pressed_buttons.clear()

    def list_targets(self) -> List[Dict[str, Any]]:
        res = self.conn.call("Target.getTargets", timeout=10.0)
        return res.get("targetInfos", [])

    def attach_matching_target(
        self, url_match: Optional[str] = None, target_id: Optional[str] = None,
        configured_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        pattern = url_match or self.url_match
        with self._lock:
            targets = self.list_targets()
            page_targets = [t for t in targets if t.get("type") == "page"]
            chosen = None
            for t in page_targets:
                matches = t.get("targetId") == target_id if target_id else pattern in (t.get("url") or "")
                if matches:
                    chosen = t
                    break
            if chosen is None:
                return {
                    "attached": False,
                    "error": f"No page tab matching '{pattern}' found",
                    "available_pages": [
                        {"targetId": t.get("targetId"), "title": t.get("title"), "url": t.get("url")}
                        for t in page_targets
                    ],
                }

            tid = chosen["targetId"]
            if configured_url:
                live = self.conn.call("Target.getTargetInfo", {"targetId": tid}, timeout=5.0)["targetInfo"]
                if live.get("targetId") != tid or not url_within_base(live.get("url") or "", configured_url):
                    return {"attached": False, "error": "The selected tab is outside the configured cloud URL."}
                chosen = live
            remembered_url = self.configured_url if self.target_id == tid else None
            if remembered_url and not url_within_base(chosen.get("url") or "", remembered_url):
                remembered_url = None
            session_url = configured_url or remembered_url
            if self.session_id and self.target_id == tid:
                self.target_url = chosen.get("url")
                self.target_title = chosen.get("title")
                self.configured_url = session_url
                self.url_match = session_url or pattern
                return self.health()

            old_session = self.session_id
            if old_session:
                self.release_inputs()
            res = self.conn.call(
                "Target.attachToTarget",
                {"targetId": tid, "flatten": True},
                timeout=10.0,
            )
            sid = res["sessionId"]
            self.target_id = tid
            self.session_id = sid
            self.target_url = chosen.get("url")
            self.target_title = chosen.get("title")
            self.configured_url = session_url
            self.url_match = session_url or pattern
            if old_session:
                try:
                    self.conn.call("Target.detachFromTarget", {"sessionId": old_session}, timeout=5.0)
                except CDPError:
                    pass

            # Enable core domains & keep compositor rendering even when Chrome is occluded/on another Space
            for method, params in (
                ("Page.enable", None),
                ("Runtime.enable", None),
                ("Emulation.setFocusEmulationEnabled", {"enabled": True}),
                ("Page.setWebLifecycleState", {"state": "active"}),
            ):
                try:
                    self.conn.call(method, params=params, session_id=sid, timeout=5.0)
                except Exception:
                    pass
            return self.health()

    def ensure_attached(self) -> str:
        if not self.conn.alive:
            raise CDPError(f"Chrome CDP connection dropped ({self.conn.last_error}); restart bridge.")
        if not self.session_id:
            info = self.attach_matching_target(
                self.url_match, target_id=self.target_id if self.configured_url else None,
                configured_url=self.configured_url,
            )
            if not info.get("attached"):
                raise CDPError(info.get("error", "Not attached to cloud game tab"))
        assert self.session_id is not None
        return self.session_id

    def call_cdp(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        browser: bool = False,
        timeout: float = 15.0,
    ) -> Dict[str, Any]:
        sid = None if browser else self.ensure_attached()
        if method not in ("Input.dispatchKeyEvent", "Input.dispatchMouseEvent") or browser:
            return self.conn.call(method, params=params, session_id=sid, timeout=timeout)
        with self._input_lock:
            event = params or {}
            code = str(event.get("code") or event.get("key") or event.get("windowsVirtualKeyCode"))
            if method == "Input.dispatchKeyEvent" and event.get("type") in ("keyDown", "rawKeyDown"):
                self._pressed_keys[code] = dict(event)
            elif method == "Input.dispatchMouseEvent" and event.get("type") == "mousePressed":
                self._pressed_buttons[str(event.get("button", "left"))] = dict(event)
            # Record a press before transmission. A timeout can happen after
            # Chrome accepted it, and a later release must still clean it up.
            # CDP requires the active modifier mask on every keyboard and mouse event.
            modifiers = int(event.get("modifiers", 0))
            released_code = code if event.get("type") == "keyUp" else None
            for held_code, held in self._pressed_keys.items():
                if held_code != released_code:
                    modifiers |= CDP_MODIFIERS.get(held.get("key", ""), 0)
            result = self.conn.call(method, params={**event, "modifiers": modifiers},
                                    session_id=sid, timeout=timeout)
            if method == "Input.dispatchKeyEvent":
                if event.get("type") == "keyUp":
                    self._pressed_keys.pop(code, None)
            elif event.get("type") == "mouseReleased":
                self._pressed_buttons.pop(str(event.get("button", "left")), None)
            return result

    def release_inputs(self) -> Dict[str, Any]:
        """Release every key/button held through this persistent bridge."""
        errors = []
        released = 0
        with self._input_lock:
            session_id = self.session_id
            if not session_id:
                self._pressed_keys.clear()
                self._pressed_buttons.clear()
                return {"ok": True, "released": 0, "errors": []}
            for code, event in list(self._pressed_keys.items()):
                try:
                    self.conn.call(
                        "Input.dispatchKeyEvent", {**event, "type": "keyUp", "modifiers": 0},
                        session_id=session_id, timeout=5.0,
                    )
                    self._pressed_keys.pop(code, None)
                    released += 1
                except CDPError as exc:
                    errors.append(str(exc))
            for button, event in list(self._pressed_buttons.items()):
                try:
                    self.conn.call(
                        "Input.dispatchMouseEvent", {**event, "type": "mouseReleased", "buttons": 0, "modifiers": 0},
                        session_id=session_id, timeout=5.0,
                    )
                    self._pressed_buttons.pop(button, None)
                    released += 1
                except CDPError as exc:
                    errors.append(str(exc))
        return {"ok": not errors, "released": released, "errors": errors}

    def eval_js(self, expr: str, await_promise: bool = False, timeout: float = 15.0) -> Any:
        res = self.call_cdp(
            "Runtime.evaluate",
            {
                "expression": expr,
                "returnByValue": True,
                "awaitPromise": await_promise,
                "userGesture": True,
            },
            timeout=timeout,
        )
        if "exceptionDetails" in res:
            details = res["exceptionDetails"]
            exc = details.get("exception", {})
            desc = exc.get("description") or details.get("text") or str(details)
            raise CDPError(f"JS exception: {desc}")
        return res.get("result", {}).get("value")

    def health(self) -> Dict[str, Any]:
        return {
            "ok": self.conn.alive,
            "protocol_version": BRIDGE_PROTOCOL_VERSION,
            "browser_mode": self.browser_mode,
            "browser_profile": self.browser_profile,
            "attached": bool(self.conn.alive and self.session_id),
            "ws_url": self.ws_url,
            "target_id": self.target_id,
            "session_id": self.session_id,
            "url": self.target_url,
            "title": self.target_title,
            "configured_url": self.configured_url,
            "uptime_sec": round(time.time() - self.started_at, 1),
            "last_error": self.conn.last_error,
            "pid": os.getpid(),
            "held_keys": list(self._pressed_keys),
            "held_buttons": list(self._pressed_buttons),
        }


def run_bridge_server(
    host: str = DEFAULT_BRIDGE_HOST,
    port: Optional[int] = None,
    ws_url: Optional[str] = None,
    chrome_port: int = 9222,
    url_match: str = DEFAULT_URL_MATCH,
    pid_file: Path = DEFAULT_PID_FILE,
    browser_mode: Optional[str] = None,
) -> None:
    # Explicit WebSocket callers predate managed Chrome and keep their existing
    # browser connection unless they request isolated provenance themselves.
    mode = browser_mode or ("existing" if ws_url else "isolated")
    if mode not in ("isolated", "existing"):
        raise ValueError("Browser mode must be isolated or existing.")
    if port is None:
        port = DEFAULT_BRIDGE_PORT if mode == "isolated" else EXISTING_BRIDGE_PORT
    browser_profile = None
    if mode == "isolated":
        try:
            loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise CDPError("The isolated bridge must bind to a loopback address such as 127.0.0.1.")
        from .isolated_chrome import find_browser_ws, profile_path

        verified_ws = find_browser_ws()
        if not verified_ws:
            raise CDPError("AZP's isolated Chrome is not running. Start it with: python3 azp.py bridge start")
        if ws_url is not None and ws_url != verified_ws:
            raise CDPError("The supplied debugger endpoint does not belong to AZP's isolated Chrome. Run python3 azp.py bridge start.")
        resolved_ws = verified_ws
        browser_profile = str(profile_path())
    else:
        resolved_ws = discover_browser_ws_url(explicit_ws=ws_url, port=chrome_port)
    # The original unsuffixed PID file belongs to the existing-browser port.
    if pid_file == DEFAULT_PID_FILE and port != EXISTING_BRIDGE_PORT:
        pid_file = DEFAULT_PID_FILE.with_name(f"azp_cdp_bridge_{port}.pid")
    print(f"[azp-bridge] Connecting to {mode} Chrome.", flush=True)
    if mode == "existing":
        print("[azp-bridge] Approve Chrome's remote debugging request when prompted.", flush=True)
    state = BridgeState(resolved_ws, url_match=url_match, browser_mode=mode, browser_profile=browser_profile)
    print(f"[azp-bridge] Connected to {mode} Chrome.", flush=True)

    server_ref: List[Optional[ThreadingHTTPServer]] = [None]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, data: Dict[str, Any]) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send_json(200, state.health())
            elif self.path == "/targets":
                try:
                    self._send_json(200, {"ok": True, "targets": state.list_targets()})
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error": str(exc)})
            else:
                self._send_json(404, {"ok": False, "error": f"Unknown path {self.path}"})

        def do_POST(self) -> None:
            try:
                body = self._read_json()
                if self.path == "/cdp":
                    res = state.call_cdp(
                        method=body["method"],
                        params=body.get("params"),
                        browser=bool(body.get("browser", False)),
                        timeout=float(body.get("timeout", 15.0)),
                    )
                    self._send_json(200, {"ok": True, "result": res})
                elif self.path == "/eval":
                    val = state.eval_js(
                        expr=body["expr"],
                        await_promise=bool(body.get("await_promise", False)),
                        timeout=float(body.get("timeout", 15.0)),
                    )
                    self._send_json(200, {"ok": True, "value": val})
                elif self.path == "/reattach":
                    info = state.attach_matching_target(
                        body.get("url_match"), body.get("target_id"), body.get("configured_url")
                    )
                    self._send_json(200, info)
                elif self.path == "/release-inputs":
                    self._send_json(200, state.release_inputs())
                elif self.path == "/shutdown":
                    state.release_inputs()
                    self._send_json(200, {"ok": True, "shutting_down": True})
                    srv = server_ref[0]
                    if srv is not None:
                        threading.Thread(target=srv.shutdown, daemon=True).start()
                else:
                    self._send_json(404, {"ok": False, "error": f"Unknown path {self.path}"})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})

    ThreadingHTTPServer.allow_reuse_address = True
    httpd = ThreadingHTTPServer((host, port), Handler)
    server_ref[0] = httpd
    pid_file.write_text(str(os.getpid()), encoding="utf-8")

    def _handle_sig(_signum: int, _frame: Any) -> None:
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    print(f"[azp-bridge] Listening on http://{host}:{port}", flush=True)
    try:
        httpd.serve_forever()
    finally:
        state.release_inputs()
        state.conn.close()
        try:
            pid_file.unlink()
        except OSError:
            pass
        print("[azp-bridge] Stopped.", flush=True)


class BridgeClient:
    """Thin HTTP client talking to the persistent local CDP bridge daemon."""

    def __init__(self, host: str = DEFAULT_BRIDGE_HOST, port: int = DEFAULT_BRIDGE_PORT) -> None:
        self.base_url = f"http://{host}:{port}"
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _req(self, method: str, path: str, body: Optional[Dict[str, Any]] = None, timeout: float = 20.0) -> Dict[str, Any]:
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                err_obj = json.loads(raw)
                raise CDPError(err_obj.get("error", raw)) from exc
            except json.JSONDecodeError:
                raise CDPError(f"HTTP {exc.code}: {raw}") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise CDPError(
                f"AZP CDP bridge is not running at {self.base_url}. "
                f"Start it first with: python3 azp.py bridge start"
            ) from exc

    def health(self) -> Dict[str, Any]:
        return self._req("GET", "/health", timeout=5.0)

    def targets(self) -> List[Dict[str, Any]]:
        return self._req("GET", "/targets", timeout=10.0)["targets"]

    def reattach(
        self, url_match: Optional[str] = None, target_id: Optional[str] = None,
        configured_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._req(
            "POST", "/reattach",
            {"url_match": url_match, "target_id": target_id, "configured_url": configured_url},
            timeout=20.0,
        )

    def release_inputs(self) -> Dict[str, Any]:
        return self._req("POST", "/release-inputs", {}, timeout=15.0)

    def cdp(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        browser: bool = False,
        timeout: float = 15.0,
    ) -> Dict[str, Any]:
        res = self._req(
            "POST",
            "/cdp",
            {"method": method, "params": params or {}, "browser": browser, "timeout": timeout},
            timeout=timeout + 3.0,
        )
        return res["result"]

    def eval(self, expr: str, await_promise: bool = False, timeout: float = 15.0) -> Any:
        res = self._req(
            "POST",
            "/eval",
            {"expr": expr, "await_promise": await_promise, "timeout": timeout},
            timeout=timeout + 3.0,
        )
        return res.get("value")

    def shutdown(self) -> Dict[str, Any]:
        return self._req("POST", "/shutdown", {}, timeout=5.0)


def main() -> None:
    parser = argparse.ArgumentParser(description="AZP persistent CDP bridge daemon")
    parser.add_argument("--host", default=DEFAULT_BRIDGE_HOST)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--browser", choices=("isolated", "existing"), default="isolated")
    parser.add_argument("--chrome-port", type=int, default=9222)
    parser.add_argument("--ws-url", default=None)
    parser.add_argument("--url-match", default=DEFAULT_URL_MATCH)
    args = parser.parse_args()
    run_bridge_server(
        host=args.host,
        port=args.port,
        ws_url=args.ws_url,
        chrome_port=args.chrome_port,
        url_match=args.url_match,
        browser_mode=args.browser,
    )


if __name__ == "__main__":
    main()
