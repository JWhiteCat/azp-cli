"""Bridge daemon lifecycle, file locking, provenance checks, and cloud launch helpers."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from . import cloud, isolated_chrome
from .bridge_auth import (
    BRIDGE_PROTOCOL_VERSION,
    EXISTING_BRIDGE_PORT,
    _is_loopback_host,
)
from .bridge_client import BridgeClient
from .cdp_ws import CDPError

ISOLATED_BRIDGE_STARTUP_TIMEOUT = 15.0
EXISTING_BRIDGE_STARTUP_TIMEOUT = 300.0


class _BridgeMismatch(CDPError):
    """A different browser owns the selected bridge port."""


def _lock_uid() -> int:
    getuid = getattr(os, "getuid", None)
    return getuid() if getuid is not None else 0


def _bridge_log_dir() -> Path:
    return Path(tempfile.gettempdir()) if os.name == "nt" else Path("/tmp")


@contextmanager
def file_lock(lock_path: Path, *, nonblocking: bool = False, busy_message: str = "") -> Iterator[None]:
    """Acquire an advisory POSIX flock when available."""
    try:
        import fcntl
    except ImportError:
        fcntl = None
    with lock_path.open("a") as lock:
        if fcntl is not None:
            flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0)
            try:
                fcntl.flock(lock, flags)
            except BlockingIOError as exc:
                raise RuntimeError(busy_message or f"Lock is already held: {lock_path}") from exc
        yield


def _resolve_cli_attr(name: str, current: Any, original: Any) -> Any:
    """Resolve an attribute through the azp_macos.cli facade when monkeypatched there."""
    facade = sys.modules.get("azp_macos.cli")
    if facade is not None:
        facade_val = getattr(facade, name, original)
        if facade_val is not original:
            return facade_val
    return current


def _bridge_client(args: argparse.Namespace) -> BridgeClient:
    if args.backend != "cloud":
        raise ValueError(f"{args.cmd} requires the Chrome cloud backend. Use --backend cloud.")
    if not _is_loopback_host(args.bridge_host):
        raise ValueError("桥接地址必须是本机回环地址（如 127.0.0.1 或 localhost）。")
    client_cls = _resolve_cli_attr("BridgeClient", BridgeClient, _ORIG_BRIDGE_CLIENT)
    return client_cls(host=args.bridge_host, port=args.bridge_port)


def _check_bridge(args: argparse.Namespace, health: dict) -> None:
    # Daemons from before browser isolation only support existing sessions.
    if health.get("browser_mode", "existing") != args.browser:
        raise _BridgeMismatch(f"端口 {args.bridge_port} 上的桥接属于另一种浏览器模式，请检查 --bridge-port。")
    if args.browser == "isolated" and health.get("browser_profile") != str(isolated_chrome.profile_path()):
        raise _BridgeMismatch("此桥接使用了其他浏览器数据目录，请检查端口和专用目录。")


def _client(args: argparse.Namespace) -> BridgeClient:
    bridge_client_fn = _resolve_cli_attr("_bridge_client", _bridge_client, _ORIG_BRIDGE_CLIENT_FN)
    check_bridge_fn = _resolve_cli_attr("_check_bridge", _check_bridge, _ORIG_CHECK_BRIDGE)
    client = bridge_client_fn(args)
    health = client.health()
    check_bridge_fn(args, health)
    if args.browser == "isolated":
        endpoint = isolated_chrome.find_browser_ws()
        if not endpoint or endpoint != health.get("ws_url"):
            raise CDPError("专用 Chrome 已退出或重启，请运行 cloud launch 重新连接。")
    return client


def _start_bridge(
    args: argparse.Namespace,
    url_match: str,
    chrome_port: int = 9222,
    ws_url: Optional[str] = None,
    foreground: bool = False,
    config: Optional[cloud.CloudConfig] = None,
) -> dict:
    lock_path = Path(tempfile.gettempdir()) / f"azp-bridge-start-{_lock_uid()}-{args.bridge_port}.lock"
    start_locked_fn = _resolve_cli_attr("_start_bridge_locked", _start_bridge_locked, _ORIG_START_BRIDGE_LOCKED)
    with file_lock(lock_path):
        result, process = start_locked_fn(args, url_match, chrome_port, ws_url, foreground, config)
    # The startup lock covers a ready daemon. A foreground caller can then wait
    # for that daemon without preventing other commands from reusing it.
    if process is not None:
        returncode = process.wait()
        if returncode:
            raise subprocess.CalledProcessError(returncode, process.args)
        return {"stopped": True}
    return result


def _start_bridge_locked(
    args: argparse.Namespace,
    url_match: str,
    chrome_port: int,
    ws_url: Optional[str],
    foreground: bool,
    config: Optional[cloud.CloudConfig],
) -> tuple[dict, Optional[subprocess.Popen]]:
    bridge_client_fn = _resolve_cli_attr("_bridge_client", _bridge_client, _ORIG_BRIDGE_CLIENT_FN)
    check_bridge_fn = _resolve_cli_attr("_check_bridge", _check_bridge, _ORIG_CHECK_BRIDGE)
    client = bridge_client_fn(args)
    try:
        h = client.health()
    except CDPError:
        h = {}
    if h:
        check_bridge_fn(args, h)
    if args.browser == "isolated":
        config = config or cloud.CloudConfig.from_env(url=args.cloud_url)
        ws_url = isolated_chrome.ensure_browser(initial_url=config.url, browser_app=config.browser_app)
    if (
        h.get("ok")
        and h.get("protocol_version", 1) >= BRIDGE_PROTOCOL_VERSION
        and (ws_url is None or h.get("ws_url") == ws_url)
    ):
        return {"already_running": True, **h}, None
    if h:
        # Restart the old local daemon on explicit launch. The game tab and Chrome login survive.
        if h.get("ok"):
            ws_url = ws_url or h.get("ws_url")
        client.shutdown()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                client.health()
            except CDPError:
                break
            time.sleep(0.1)
        else:
            raise CDPError("The previous bridge has not stopped yet. Retry bridge start.")
    cmd = [
        sys.executable,
        "-m",
        "azp_macos.bridge",
        "--browser",
        args.browser,
        "--host",
        args.bridge_host,
        "--port",
        str(args.bridge_port),
        "--chrome-port",
        str(chrome_port),
        "--url-match",
        url_match,
    ]
    if ws_url:
        cmd.extend(["--ws-url", ws_url])
    startup_timeout = (
        EXISTING_BRIDGE_STARTUP_TIMEOUT if args.browser == "existing" else ISOLATED_BRIDGE_STARTUP_TIMEOUT
    )
    if args.browser == "existing":
        print(
            f"[azp-bridge] Waiting up to {int(startup_timeout)}s for Chrome remote debugging approval. "
            "Approve the prompt in Chrome if shown.",
            file=sys.stderr,
            flush=True,
        )
    log_name = "azp_cdp_bridge" if args.bridge_port == EXISTING_BRIDGE_PORT else f"azp_cdp_bridge_{args.bridge_port}"
    log_path = _bridge_log_dir() / f"{log_name}.log"
    repo_root = str(Path(__file__).resolve().parents[1])
    if foreground:
        proc = subprocess.Popen(
            cmd,
            stdout=None,
            stderr=None,
            start_new_session=False,
            cwd=repo_root,
        )
    else:
        with log_path.open("ab") as logf:
            proc = subprocess.Popen(
                cmd,
                stdout=logf,
                stderr=logf,
                start_new_session=True,
                cwd=repo_root,
            )
    keep_proc = False
    try:
        deadline = time.monotonic() + startup_timeout
        while time.monotonic() < deadline:
            time.sleep(0.25)
            try:
                h = client.health()
            except CDPError:
                if proc.poll() is not None:
                    break
                continue
            check_bridge_fn(args, h)
            if h.get("ok") and (ws_url is None or ws_url == h.get("ws_url")):
                if h.get("pid") != proc.pid:
                    raise CDPError(f"Another process acquired bridge port {args.bridge_port} during startup.")
                keep_proc = True
                return {"started": True, "log": str(log_path), **h}, proc if foreground else None
        if foreground and proc.poll() is None:
            # Never prematurely kill a live foreground daemon; let _start_bridge wait on it.
            keep_proc = True
            return {"started": False, "foreground": True, "log": str(log_path)}, proc
        raise CDPError(f"Bridge did not connect within {int(startup_timeout)}s. Inspect {log_path}")
    finally:
        # Only this caller's child is cleaned up after a failed start.
        if not keep_proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def _launch_cloud(args: argparse.Namespace, backend: cloud.CloudBackend) -> dict:
    start_bridge_fn = _resolve_cli_attr("_start_bridge", _start_bridge, _ORIG_START_BRIDGE)
    if args.browser == "isolated":
        start_bridge_fn(args, backend.config.url, config=backend.config)
        return backend.launch()
    try:
        start_bridge_fn(args, backend.config.url)
    except _BridgeMismatch:
        raise
    except CDPError:
        # A cold Chrome profile may still need the user's debugging permission.
        pass
    state = backend.launch(existing_browser=True)
    if state.get("launched") and state.get("attached") is False:
        try:
            start_bridge_fn(args, backend.config.url)
        except CDPError:
            return state
        state = backend.launch(existing_browser=True)
    return state


_ORIG_BRIDGE_CLIENT = BridgeClient
_ORIG_BRIDGE_CLIENT_FN = _bridge_client
_ORIG_CHECK_BRIDGE = _check_bridge
_ORIG_START_BRIDGE = _start_bridge
_ORIG_START_BRIDGE_LOCKED = _start_bridge_locked
