"""Persistent local CDP bridge facade for AZP's isolated or existing Chrome sessions."""

from __future__ import annotations

import argparse
import signal
import urllib.request
from pathlib import Path

from .bridge_auth import (
    BRIDGE_PROTOCOL_VERSION,
    BRIDGE_RUN_DIR_ENV,
    BRIDGE_TOKEN_ENV,
    BRIDGE_TOKEN_HEADER,
    DEFAULT_BRIDGE_HOST,
    DEFAULT_BRIDGE_PORT,
    DEFAULT_PID_FILE,
    DEFAULT_URL_MATCH,
    EXISTING_BRIDGE_PORT,
    MAX_REQUEST_BODY_BYTES,
    _cleanup_token_file,
    _ensure_private_dir,
    _is_loopback_host,
    _is_valid_loopback_host_header,
    _write_token_file,
    default_runtime_dir,
    default_token_file,
    url_within_base,
)
from .bridge_client import BridgeClient
from .bridge_server import (
    CDP_MODIFIERS,
    CHROME_DEVTOOLS_PORT_PATHS,
    BridgeHTTPServer,
    BridgeState,
    ThreadingHTTPServer,
    _build_chrome_devtools_port_paths,
    _DEFAULT_DEVTOOLS_PATHS,
    _HTTPRequestError,
    discover_browser_ws_url,
    make_bridge_handler,
    run_bridge_server,
)
from .cdp_ws import CDPConnection, CDPError

__all__ = [
    "BRIDGE_PROTOCOL_VERSION",
    "BRIDGE_RUN_DIR_ENV",
    "BRIDGE_TOKEN_ENV",
    "BRIDGE_TOKEN_HEADER",
    "BridgeClient",
    "BridgeHTTPServer",
    "BridgeState",
    "CDPConnection",
    "CDPError",
    "CDP_MODIFIERS",
    "CHROME_DEVTOOLS_PORT_PATHS",
    "DEFAULT_BRIDGE_HOST",
    "DEFAULT_BRIDGE_PORT",
    "DEFAULT_PID_FILE",
    "DEFAULT_URL_MATCH",
    "EXISTING_BRIDGE_PORT",
    "MAX_REQUEST_BODY_BYTES",
    "Path",
    "ThreadingHTTPServer",
    "_DEFAULT_DEVTOOLS_PATHS",
    "_HTTPRequestError",
    "_build_chrome_devtools_port_paths",
    "_cleanup_token_file",
    "_ensure_private_dir",
    "_is_loopback_host",
    "_is_valid_loopback_host_header",
    "_write_token_file",
    "default_runtime_dir",
    "default_token_file",
    "discover_browser_ws_url",
    "main",
    "make_bridge_handler",
    "run_bridge_server",
    "signal",
    "url_within_base",
    "urllib",
]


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
