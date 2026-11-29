"""Persistent local CDP bridge for AZP's isolated or existing Chrome sessions."""

from __future__ import annotations

import argparse
import hmac
import http.client
import ipaddress
import json
import os
import secrets
import signal
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Type
from urllib.parse import urlsplit

from .cdp_ws import CDPConnection, CDPError

DEFAULT_BRIDGE_HOST = "127.0.0.1"
EXISTING_BRIDGE_PORT = 19222
DEFAULT_BRIDGE_PORT = 19223
DEFAULT_URL_MATCH = "azurpromilia.manjuu.com/cloudgame"
DEFAULT_PID_FILE = Path("/tmp/azp_cdp_bridge.pid")
BRIDGE_PROTOCOL_VERSION = 4
BRIDGE_TOKEN_HEADER = "X-AZP-Token"
BRIDGE_TOKEN_ENV = "AZP_BRIDGE_TOKEN"
BRIDGE_RUN_DIR_ENV = "AZP_BRIDGE_RUN_DIR"
MAX_REQUEST_BODY_BYTES = 4 * 1024 * 1024
CDP_MODIFIERS = {"Alt": 1, "Control": 2, "Meta": 4, "Shift": 8}


def _build_chrome_devtools_port_paths() -> List[Path]:
    paths = [
        Path.home() / "Library/Application Support/Google/Chrome/DevToolsActivePort",
        Path.home() / "Library/Application Support/Google/Chrome Canary/DevToolsActivePort",
        Path.home() / "Library/Application Support/Chromium/DevToolsActivePort",
        Path.home() / ".config/google-chrome/DevToolsActivePort",
        Path.home() / ".config/chromium/DevToolsActivePort",
    ]
    local_appdata = os.environ.get("LOCALAPPDATA", "").strip()
    if local_appdata:
        candidate = Path(local_appdata)
        if candidate.is_absolute():
            paths.append(candidate / "Google/Chrome/User Data/DevToolsActivePort")
    return paths


_DEFAULT_DEVTOOLS_PATHS = _build_chrome_devtools_port_paths()
CHROME_DEVTOOLS_PORT_PATHS = list(_DEFAULT_DEVTOOLS_PATHS)


def _is_loopback_host(host: str) -> bool:
    if not host:
        return False
    normalized = host.strip().lower()
    if normalized == "localhost":
        return True
    if normalized.startswith("[") and normalized.endswith("]"):
        normalized = normalized[1:-1]
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _is_valid_loopback_host_header(host_header: Optional[str]) -> bool:
    """Strictly validate an HTTP Host header against loopback origins."""
    if not host_header:
        return False
    value = host_header.strip()
    if not value or any(ch.isspace() or ch in "/@" for ch in value):
        return False
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            return False
        addr = value[1:end]
        rest = value[end + 1:]
        if rest:
            if not rest.startswith(":"):
                return False
            port_str = rest[1:]
            if not port_str.isdigit() or not (1 <= int(port_str) <= 65535):
                return False
        try:
            return ipaddress.IPv6Address(addr).is_loopback
        except ValueError:
            return False
    if ":" in value:
        host_part, port_str = value.split(":", 1)
        if ":" in port_str or not port_str.isdigit() or not (1 <= int(port_str) <= 65535):
            return False
    else:
        host_part = value
    lowered = host_part.lower()
    if lowered == "localhost":
        return True
    try:
        return ipaddress.IPv4Address(lowered).is_loopback
    except ValueError:
        return False


def default_runtime_dir() -> Path:
    """Return a user-private runtime directory for bridge token files."""
    override = os.environ.get(BRIDGE_RUN_DIR_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/AZP/run"
    if os.name == "posix":
        return Path(tempfile.gettempdir()) / f"azp-run-{os.getuid()}"
    base = os.environ.get("LOCALAPPDATA", "").strip()
    if base and Path(base).is_absolute():
        return Path(base) / "AZP" / "run"
    return Path(tempfile.gettempdir()) / "azp-run"


def default_token_file(port: int) -> Path:
    return default_runtime_dir() / f"bridge_{port}.token"


def _ensure_private_dir(path: Path) -> None:
    if path.is_symlink():
        raise CDPError(f"Refusing to use symlinked runtime directory: {path}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "posix":
        os.chmod(path, 0o700)


def _write_token_file(path: Path, token: str) -> None:
    _ensure_private_dir(path.parent)
    if path.is_symlink():
        raise CDPError(f"Refusing to write symlinked token file: {path}")
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(tmp), flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(token + "\n")
            handle.flush()
        if os.name == "posix":
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _cleanup_token_file(path: Path, expected_token: str) -> None:
    try:
        current = path.read_text(encoding="utf-8").strip()
        if current and hmac.compare_digest(current, expected_token):
            path.unlink()
    except OSError:
        pass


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
    candidates = (
        CHROME_DEVTOOLS_PORT_PATHS
        if CHROME_DEVTOOLS_PORT_PATHS != _DEFAULT_DEVTOOLS_PATHS
        else _build_chrome_devtools_port_paths()
    )
    for path in candidates:
        if not path.is_absolute():
            continue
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
    """Manages the persistent browser WebSocket and attached cloud-game tab session.

    Lock ordering (strict DAG, never invert):
      1. ``_lock`` (serializes attach/reattach operations)
      2. ``_input_lock`` (serializes key/mouse dispatch and input release)
      3. ``_state_lock`` (leaf lock for in-memory session/input fields; NEVER held
         across ``self.conn.call(...)`` so the CDP reader thread's ``_on_cdp_event``
         can never deadlock with an in-flight CDP call)
    """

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
        self._state_lock = threading.RLock()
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
            with self._state_lock:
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
        with self._lock:
            with self._state_lock:
                pattern = url_match or self.url_match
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

            with self._state_lock:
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
            with self._state_lock:
                detach_session = self.session_id
                self.target_id = tid
                self.session_id = sid
                self.target_url = chosen.get("url")
                self.target_title = chosen.get("title")
                self.configured_url = session_url
                self.url_match = session_url or pattern
                self._pressed_keys.clear()
                self._pressed_buttons.clear()
            if detach_session and detach_session != sid:
                try:
                    self.conn.call("Target.detachFromTarget", {"sessionId": detach_session}, timeout=5.0)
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
        with self._state_lock:
            sid = self.session_id
            if sid:
                return sid
            url_match = self.url_match
            target_id = self.target_id if self.configured_url else None
            configured_url = self.configured_url
        info = self.attach_matching_target(
            url_match, target_id=target_id, configured_url=configured_url,
        )
        if not info.get("attached"):
            raise CDPError(info.get("error", "Not attached to cloud game tab"))
        sid = info.get("session_id")
        if not sid:
            raise CDPError("Not attached to cloud game tab")
        return sid

    def call_cdp(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        browser: bool = False,
        timeout: float = 15.0,
    ) -> Dict[str, Any]:
        if method not in ("Input.dispatchKeyEvent", "Input.dispatchMouseEvent") or browser:
            sid = None if browser else self.ensure_attached()
            return self.conn.call(method, params=params, session_id=sid, timeout=timeout)

        event = params or {}
        code = str(event.get("code") or event.get("key") or event.get("windowsVirtualKeyCode"))
        is_key = method == "Input.dispatchKeyEvent"
        event_type = event.get("type")

        # Resolve the session before acquiring _input_lock (preserving lock order
        # _lock -> _input_lock -> _state_lock), then re-check session_id under
        # _state_lock so a concurrent detach cannot leave phantom held keys.
        for _ in range(2):
            sid = self.ensure_attached()
            with self._input_lock:
                with self._state_lock:
                    if self.session_id != sid:
                        continue
                    if is_key and event_type in ("keyDown", "rawKeyDown"):
                        self._pressed_keys[code] = dict(event)
                    elif not is_key and event_type == "mousePressed":
                        self._pressed_buttons[str(event.get("button", "left"))] = dict(event)
                    # Record a press before transmission. A timeout can happen after
                    # Chrome accepted it, and a later release must still clean it up.
                    # CDP requires the active modifier mask on every keyboard and mouse event.
                    modifiers = int(event.get("modifiers", 0))
                    released_code = code if is_key and event_type == "keyUp" else None
                    for held_code, held in self._pressed_keys.items():
                        if held_code != released_code:
                            modifiers |= CDP_MODIFIERS.get(held.get("key", ""), 0)
                    dispatch_params = {**event, "modifiers": modifiers}
                result = self.conn.call(method, params=dispatch_params, session_id=sid, timeout=timeout)
                with self._state_lock:
                    if self.session_id == sid:
                        if is_key and event_type == "keyUp":
                            self._pressed_keys.pop(code, None)
                        elif not is_key and event_type == "mouseReleased":
                            self._pressed_buttons.pop(str(event.get("button", "left")), None)
                return result
        raise CDPError("Target detached concurrently during input dispatch.")

    def release_inputs(self) -> Dict[str, Any]:
        """Release every key/button held through this persistent bridge."""
        errors = []
        released = 0
        with self._input_lock:
            with self._state_lock:
                session_id = self.session_id
                if not session_id:
                    self._pressed_keys.clear()
                    self._pressed_buttons.clear()
                    return {"ok": True, "released": 0, "errors": []}
                keys_snapshot = list(self._pressed_keys.items())
                buttons_snapshot = list(self._pressed_buttons.items())
            for code, event in keys_snapshot:
                try:
                    self.conn.call(
                        "Input.dispatchKeyEvent", {**event, "type": "keyUp", "modifiers": 0},
                        session_id=session_id, timeout=5.0,
                    )
                    with self._state_lock:
                        if self.session_id == session_id:
                            self._pressed_keys.pop(code, None)
                    released += 1
                except CDPError as exc:
                    errors.append(str(exc))
            for button, event in buttons_snapshot:
                try:
                    self.conn.call(
                        "Input.dispatchMouseEvent", {**event, "type": "mouseReleased", "buttons": 0, "modifiers": 0},
                        session_id=session_id, timeout=5.0,
                    )
                    with self._state_lock:
                        if self.session_id == session_id:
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
        with self._state_lock:
            alive = self.conn.alive
            session_id = self.session_id
            return {
                "ok": alive,
                "protocol_version": BRIDGE_PROTOCOL_VERSION,
                "browser_mode": self.browser_mode,
                "browser_profile": self.browser_profile,
                "attached": bool(alive and session_id),
                "ws_url": self.ws_url,
                "target_id": self.target_id,
                "session_id": session_id,
                "url": self.target_url,
                "title": self.target_title,
                "configured_url": self.configured_url,
                "uptime_sec": round(time.time() - self.started_at, 1),
                "last_error": self.conn.last_error,
                "pid": os.getpid(),
                "held_keys": list(self._pressed_keys),
                "held_buttons": list(self._pressed_buttons),
            }


class _HTTPRequestError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def make_bridge_handler(
    state: BridgeState,
    auth_token: str,
    server_ref: Optional[List[Optional[ThreadingHTTPServer]]] = None,
    max_body_bytes: int = MAX_REQUEST_BODY_BYTES,
) -> Type[BaseHTTPRequestHandler]:
    """Build the authenticated, CSRF/DNS-rebinding-hardened HTTP handler."""
    ref = server_ref if server_ref is not None else [None]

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

        def _authorize_request(self, *, require_json: bool = False) -> bool:
            if not _is_valid_loopback_host_header(self.headers.get("Host")):
                self._send_json(403, {"ok": False, "error": "Invalid Host header; loopback required."})
                return False
            if self.headers.get("Origin") is not None:
                self._send_json(403, {"ok": False, "error": "Cross-origin requests are forbidden."})
                return False
            provided = self.headers.get(BRIDGE_TOKEN_HEADER)
            if not provided or not hmac.compare_digest(provided, auth_token):
                self._send_json(401, {"ok": False, "error": f"Missing or invalid {BRIDGE_TOKEN_HEADER}."})
                return False
            if require_json:
                content_type = self.headers.get("Content-Type") or ""
                media_type = content_type.split(";", 1)[0].strip().lower()
                if media_type != "application/json":
                    self._send_json(415, {"ok": False, "error": "Content-Type must be application/json."})
                    return False
            return True

        def _read_json(self) -> Dict[str, Any]:
            if self.headers.get("Transfer-Encoding") is not None:
                raise _HTTPRequestError(400, "Transfer-Encoding is not supported.")
            content_lengths = self.headers.get_all("Content-Length") or []
            if len(content_lengths) > 1:
                raise _HTTPRequestError(400, "Multiple Content-Length headers are not allowed.")
            if content_lengths:
                raw_len = content_lengths[0].strip()
                if not raw_len or not raw_len.isascii():
                    raise _HTTPRequestError(400, "Invalid Content-Length header.")
                try:
                    length = int(raw_len)
                except ValueError as exc:
                    raise _HTTPRequestError(400, "Invalid Content-Length header.") from exc
                if length < 0 or raw_len.startswith("+"):
                    raise _HTTPRequestError(400, "Invalid Content-Length header.")
            else:
                length = 0
            if length > max_body_bytes:
                raise _HTTPRequestError(413, f"Request body exceeds limit of {max_body_bytes} bytes.")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise _HTTPRequestError(400, "Invalid JSON request body.") from exc
            if not isinstance(parsed, dict):
                raise _HTTPRequestError(400, "JSON request body must be an object.")
            return parsed

        def do_GET(self) -> None:
            if not self._authorize_request(require_json=False):
                return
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
            if not self._authorize_request(require_json=True):
                return
            try:
                body = self._read_json()
                if self.path == "/cdp":
                    if "method" not in body:
                        raise _HTTPRequestError(400, "Missing required field 'method'.")
                    res = state.call_cdp(
                        method=body["method"],
                        params=body.get("params"),
                        browser=bool(body.get("browser", False)),
                        timeout=float(body.get("timeout", 15.0)),
                    )
                    self._send_json(200, {"ok": True, "result": res})
                elif self.path == "/eval":
                    if "expr" not in body:
                        raise _HTTPRequestError(400, "Missing required field 'expr'.")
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
                    srv = ref[0]
                    if srv is not None:
                        threading.Thread(target=srv.shutdown, daemon=True).start()
                else:
                    self._send_json(404, {"ok": False, "error": f"Unknown path {self.path}"})
            except _HTTPRequestError as exc:
                self._send_json(exc.status, {"ok": False, "error": exc.message})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})

    return Handler


def run_bridge_server(
    host: str = DEFAULT_BRIDGE_HOST,
    port: Optional[int] = None,
    ws_url: Optional[str] = None,
    chrome_port: int = 9222,
    url_match: str = DEFAULT_URL_MATCH,
    pid_file: Path = DEFAULT_PID_FILE,
    browser_mode: Optional[str] = None,
    token: Optional[str] = None,
    token_file: Optional[Path] = None,
) -> None:
    # Explicit WebSocket callers predate managed Chrome and keep their existing
    # browser connection unless they request isolated provenance themselves.
    mode = browser_mode or ("existing" if ws_url else "isolated")
    if mode not in ("isolated", "existing"):
        raise ValueError("Browser mode must be isolated or existing.")
    if not _is_loopback_host(host):
        raise CDPError("The CDP bridge must bind to a loopback address such as 127.0.0.1.")
    if port is None:
        port = DEFAULT_BRIDGE_PORT if mode == "isolated" else EXISTING_BRIDGE_PORT
    browser_profile = None
    if mode == "isolated":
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

    auth_token = (token or os.environ.get(BRIDGE_TOKEN_ENV, "")).strip() or secrets.token_urlsafe(32)
    server_ref: List[Optional[ThreadingHTTPServer]] = [None]
    handler_cls = make_bridge_handler(state, auth_token, server_ref=server_ref)

    ThreadingHTTPServer.allow_reuse_address = True
    httpd = ThreadingHTTPServer((host, port), handler_cls)
    server_ref[0] = httpd
    bound_port = port if port else httpd.server_port
    resolved_token_file = Path(token_file) if token_file is not None else default_token_file(bound_port)
    _write_token_file(resolved_token_file, auth_token)
    pid_file.write_text(str(os.getpid()), encoding="utf-8")

    def _handle_sig(_signum: int, _frame: Any) -> None:
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    print(f"[azp-bridge] Listening on http://{host}:{bound_port}", flush=True)
    try:
        httpd.serve_forever()
    finally:
        state.release_inputs()
        state.conn.close()
        try:
            httpd.server_close()
        except Exception:
            pass
        _cleanup_token_file(resolved_token_file, auth_token)
        try:
            pid_file.unlink()
        except OSError:
            pass
        print("[azp-bridge] Stopped.", flush=True)


class BridgeClient:
    """Thin HTTP client talking to the persistent local CDP bridge daemon."""

    def __init__(
        self,
        host: str = DEFAULT_BRIDGE_HOST,
        port: int = DEFAULT_BRIDGE_PORT,
        token: Optional[str] = None,
        token_file: Optional[Path] = None,
    ) -> None:
        self.host = host
        self.port = port
        if ":" in host and not host.startswith("["):
            self.base_url = f"http://[{host}]:{port}"
        else:
            self.base_url = f"http://{host}:{port}"
        self._token = token.strip() if token else None
        self.token_file = Path(token_file) if token_file is not None else default_token_file(port)
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _resolve_token(self) -> Optional[str]:
        if self._token:
            return self._token
        env_token = os.environ.get(BRIDGE_TOKEN_ENV, "").strip()
        if env_token:
            return env_token
        try:
            value = self.token_file.read_text(encoding="utf-8").strip()
            return value or None
        except OSError:
            return None

    def _req(self, method: str, path: str, body: Optional[Dict[str, Any]] = None, timeout: float = 20.0) -> Dict[str, Any]:
        data = None
        headers: Dict[str, str] = {}
        token = self._resolve_token()
        if token:
            headers[BRIDGE_TOKEN_HEADER] = token
        if body is not None:
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif method.upper() == "POST":
            data = b"{}"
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
    parser.add_argument("--token-file", type=Path, default=None)
    args = parser.parse_args()
    run_bridge_server(
        host=args.host,
        port=args.port,
        ws_url=args.ws_url,
        chrome_port=args.chrome_port,
        url_match=args.url_match,
        browser_mode=args.browser,
        token_file=args.token_file,
    )


if __name__ == "__main__":
    main()
