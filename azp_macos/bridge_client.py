"""Thin HTTP client talking to the persistent local CDP bridge daemon."""

from __future__ import annotations

import http.client
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from .bridge_auth import (
    BRIDGE_TOKEN_ENV,
    BRIDGE_TOKEN_HEADER,
    DEFAULT_BRIDGE_HOST,
    DEFAULT_BRIDGE_PORT,
    default_token_file,
)
from .cdp_ws import CDPError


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
        self,
        url_match: Optional[str] = None,
        target_id: Optional[str] = None,
        configured_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._req(
            "POST",
            "/reattach",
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
