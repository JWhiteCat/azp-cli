"""Loopback host validation, URL origin matching, and bridge token-file helpers."""

from __future__ import annotations

import hmac
import ipaddress
import os
import secrets
import sys
import tempfile
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from .cdp_ws import CDPError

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
