"""Launch and reconnect to Chrome with AZP's own persistent user data directory."""

from __future__ import annotations

import http.client
import json
import math
import os
from pathlib import Path
import plistlib
import re
import subprocess
import time
from typing import Optional, Union
import urllib.request
from urllib.parse import urlsplit

from .cdp_ws import CDPError

PathLike = Union[str, Path]


class _LocalEndpointRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def profile_path(profile_dir: Optional[PathLike] = None) -> Path:
    """Resolve AZP's profile while rejecting Chrome's everyday data directories."""
    configured = profile_dir or os.environ.get("AZP_CHROME_USER_DATA_DIR")
    path = Path(configured).expanduser() if configured else Path.home() / "Library/Application Support/AZP/Chrome"
    path = path.resolve()
    support = Path.home() / "Library/Application Support"
    personal = [support / "Google" / name for name in
                ("Chrome", "Chrome Canary", "Chrome Beta", "Chrome Dev", "Chrome for Testing")]
    personal.extend((support / "Chromium", Path.home() / ".config/google-chrome",
                     Path.home() / ".config/chromium"))
    for existing in personal:
        existing = existing.resolve()
        if path == existing or existing in path.parents or path in existing.parents:
            raise ValueError("AZP_CHROME_USER_DATA_DIR must point to a dedicated AZP directory outside normal Chrome profiles.")
    return path


def chrome_binary(browser_app: str = "Google Chrome") -> Path:
    """Locate a browser executable without launching an existing application instance."""
    explicit = os.environ.get("AZP_CHROME_BINARY")
    if explicit:
        path = Path(explicit).expanduser().resolve()
        if not path.is_file() or not os.access(path, os.X_OK):
            raise CDPError(f"AZP_CHROME_BINARY is not an executable file: {path}")
        return path
    app = Path(browser_app).expanduser()
    if app.is_absolute():
        candidates = [app]
    else:
        name = browser_app if browser_app.endswith(".app") else browser_app + ".app"
        candidates = [Path("/Applications") / name, Path.home() / "Applications" / name]
    for candidate in candidates:
        if candidate.suffix == ".app":
            try:
                with (candidate / "Contents/Info.plist").open("rb") as handle:
                    executable = plistlib.load(handle)["CFBundleExecutable"]
            except (OSError, KeyError, plistlib.InvalidFileException):
                continue
            candidate = candidate / "Contents/MacOS" / executable
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.resolve()
    raise CDPError(f"Cannot locate {browser_app}. Install Chrome or set AZP_CHROME_BINARY to its executable.")


def find_browser_ws(profile_dir: Optional[PathLike] = None) -> Optional[str]:
    """Read and verify the dedicated browser endpoint without starting a process."""
    directory = profile_path(profile_dir)
    try:
        lines = (directory / "DevToolsActivePort").read_text(encoding="utf-8").splitlines()
        if len(lines) < 2 or not lines[0].isdigit():
            return None
        port = int(lines[0])
        endpoint = lines[1].strip()
        if not 1 <= port <= 65535 or not re.fullmatch(r"/devtools/browser/[A-Za-z0-9-]+", endpoint):
            return None
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _LocalEndpointRedirectHandler())
        with opener.open(f"http://127.0.0.1:{port}/json/version", timeout=0.75) as response:
            info = json.loads(response.read(65536).decode("utf-8"))
        if not isinstance(info, dict):
            return None
        actual = urlsplit(info.get("webSocketDebuggerUrl", ""))
        # The browser UUID changes on restart. Matching the exact path prevents a
        # stale file from attaching to another Chrome that reused the old port.
        if (actual.scheme != "ws" or actual.hostname not in ("127.0.0.1", "localhost", "::1")
                or actual.port != port or actual.path != endpoint or actual.query or actual.fragment
                or actual.username is not None or actual.password is not None):
            return None
        return f"ws://127.0.0.1:{port}{endpoint}"
    except (OSError, ValueError, TypeError, http.client.HTTPException):
        return None


def ensure_browser(*, initial_url: str, browser_app: str = "Google Chrome",
                   profile_dir: Optional[PathLike] = None, timeout: float = 15.0) -> str:
    """Reuse AZP's Chrome or launch it with a loopback-only ephemeral CDP port."""
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Browser startup timeout must be positive.")
    parsed = urlsplit(initial_url)
    if parsed.scheme not in ("http", "https", "file", "about"):
        raise ValueError("The initial browser URL must use http, https, file, or about.")
    directory = profile_path(profile_dir)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    deadline = time.monotonic() + timeout
    try:
        import fcntl
    except ImportError:
        fcntl = None
    with (directory / "azp-launch.lock").open("a") as lock:
        if fcntl is not None:
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise CDPError("Another AZP browser launch is still running. Retry shortly.") from exc
                    time.sleep(0.1)
        existing = find_browser_ws(directory)
        if existing:
            return existing
        binary = chrome_binary(browser_app)
        command = [str(binary), f"--user-data-dir={directory}",
                   "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
                   "--no-first-run", "--no-default-browser-check", "--disable-sync", initial_url]
        log_path = directory / "azp-chrome.log"
        with log_path.open("ab") as output:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                       start_new_session=True, close_fds=True)
        while time.monotonic() < deadline:
            endpoint = find_browser_ws(directory)
            if endpoint:
                return endpoint
            code = process.poll()
            if code is not None and code != 0:
                raise CDPError(
                    "AZP Chrome exited before its debugging endpoint became ready. "
                    f"Close any manually opened AZP profile window and retry. Details: {log_path}"
                )
            time.sleep(0.1)
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3.0)
        raise CDPError(f"AZP Chrome did not expose a debugging endpoint within {timeout:g}s. Inspect {log_path}")
