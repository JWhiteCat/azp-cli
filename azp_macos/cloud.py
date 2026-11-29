"""Chrome cloud-session lifecycle for the macOS CDP backend."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from .bridge import BRIDGE_PROTOCOL_VERSION, BridgeClient, url_within_base
from .cdp_ws import CDPError

URL_PRESETS = {
    "manjuu": "https://azurpromilia.manjuu.com/cloudgame",
    "manjuu-alt": "https://azurpromilia.manjuu.com/cloud/",
    "163": "https://cg.163.com",
    "netease": "https://cg.163.com",
}
DEFAULT_URL_PRESET = "manjuu"
DEFAULT_URL = URL_PRESETS[DEFAULT_URL_PRESET]
DEFAULT_WIDTH = 1280
DEFAULT_HEIGHT = 720


def normalize_backend_name(name: Optional[str]) -> str:
    """Keep upstream cloud aliases and the local web alias interchangeable."""
    normalized = (name or "cloud").strip().lower()
    if normalized in ("cloud", "cloud_web", "cloudweb", "cloud-web", "cloudshell", "web", "chrome"):
        return "cloud"
    if normalized == "pc":
        return normalized
    raise ValueError(f"Unknown backend {name!r}. Choose cloud or pc.")


def resolve_url(url_or_preset: Optional[str]) -> str:
    value = str(url_or_preset or DEFAULT_URL).strip() or DEFAULT_URL
    if value.lower() in URL_PRESETS:
        return URL_PRESETS[value.lower()]
    parsed = urlsplit(value)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return value
    if parsed.scheme == "file" and parsed.path:
        return value
    raise ValueError(f"Unknown cloud URL or preset {url_or_preset!r}. Choose manjuu, manjuu-alt, 163, or a URL.")


@dataclass
class CloudConfig:
    url: str = DEFAULT_URL
    width: int = DEFAULT_WIDTH
    height: int = DEFAULT_HEIGHT
    browser_app: str = "Google Chrome"

    def __post_init__(self) -> None:
        self.url = resolve_url(self.url)
        self.width = max(320, int(self.width))
        self.height = max(180, int(self.height))

    @classmethod
    def from_env(cls, **overrides: Any) -> "CloudConfig":
        values: Dict[str, Any] = {
            "url": os.environ.get("AZP_CLOUD_URL", DEFAULT_URL),
            "width": os.environ.get("AZP_CLOUD_WIDTH", DEFAULT_WIDTH),
            "height": os.environ.get("AZP_CLOUD_HEIGHT", DEFAULT_HEIGHT),
            "browser_app": os.environ.get("AZP_CLOUD_BROWSER_APP", "Google Chrome"),
        }
        values.update({key: value for key, value in overrides.items() if value is not None})
        return cls(**values)


class CloudBackend:
    """Manage the cloud tab through the persistent local Chrome bridge."""

    def __init__(self, config: Optional[CloudConfig] = None, client: Optional[BridgeClient] = None) -> None:
        self.config = config or CloudConfig.from_env()
        self.client = client or BridgeClient()

    def launch(self, *, existing_browser: bool = False) -> Dict[str, Any]:
        from .web_win import resize_chrome_window

        try:
            health = self.client.health()
            if not health.get("ok"):
                raise CDPError("Chrome CDP connection is closed. Restart the bridge.")
        except CDPError:
            if not existing_browser:
                raise CDPError("无法连接专用 Chrome。请用 cloud launch 重新启动专用桥接。")
            if sys.platform != "darwin":
                raise CDPError("Start Chrome, open the cloud URL, and run python3 azp.py bridge start.")
            subprocess.run(["open", "-a", self.config.browser_app, self.config.url], check=True)
            return {
                "launched": True,
                "attached": False,
                "url": self.config.url,
                "setup": "Enable chrome://inspect/#remote-debugging, then run python3 azp.py bridge start.",
            }

        if int(health.get("protocol_version", 0)) < BRIDGE_PROTOCOL_VERSION:
            raise CDPError("Update the running CDP bridge with python3 azp.py bridge start, then retry cloud launch.")

        targets = self.client.targets()
        page_targets = [target for target in targets if target.get("type") == "page"]
        existing = next(
            (target for target in page_targets if target.get("url") == self.config.url),
            None,
        )
        # Prefer the already attached game page when launching a preset whose
        # landing page redirects into the active game session.
        if existing is None and health.get("attached"):
            current = next((target for target in page_targets if target.get("targetId") == health.get("target_id")), None)
            if current and url_within_base(current.get("url") or "", self.config.url):
                existing = current
        # Also reuse an already-open unattached tab within the configured base URL.
        if existing is None:
            existing = next(
                (target for target in page_targets if url_within_base(target.get("url") or "", self.config.url)),
                None,
            )

        created = existing is None
        created_target_id: Optional[str] = None
        if created:
            existing = self.client.cdp(
                "Target.createTarget",
                {"url": self.config.url, "background": existing_browser},
                browser=True,
            )
            created_target_id = existing["targetId"]
        target_id = existing["targetId"]
        try:
            self._verified_target(target_id, self.config.url, wait_for_navigation=created)
            attached = self.client.reattach(target_id=target_id, configured_url=self.config.url)
            if not attached.get("attached") or attached.get("target_id") != target_id:
                raise CDPError(attached.get("error") or "Chrome attached a different cloud target.")
            if attached.get("configured_url") != self.config.url:
                raise CDPError("The CDP bridge did not remember the configured cloud URL. Restart the bridge.")
            bounds = resize_chrome_window(self.client, self.config.width, self.config.height)
            live = self._verified_target(target_id, self.config.url)
            return {
                "launched": True, "created": created, **self.client.health(),
                "url": live["url"], "window": bounds,
            }
        except Exception as exc:
            cleanup_errors = []
            if created_target_id:
                try:
                    self.client.cdp("Target.closeTarget", {"targetId": created_target_id}, browser=True)
                except CDPError as cleanup_error:
                    cleanup_errors.append(str(cleanup_error))
            previous_id = health.get("target_id")
            if health.get("attached") and previous_id and previous_id != target_id:
                try:
                    restored = self.client.reattach(
                        target_id=previous_id, configured_url=health.get("configured_url"),
                    )
                    if not restored.get("attached") or restored.get("target_id") != previous_id:
                        raise CDPError("The previous cloud target could not be restored.")
                except CDPError as cleanup_error:
                    cleanup_errors.append(str(cleanup_error))
            details = f" Cleanup details: {' '.join(cleanup_errors)}" if cleanup_errors else ""
            raise CDPError(f"Cloud launch failed for target {target_id}: {exc}.{details}") from exc

    def _verified_target(
        self, target_id: str, configured_url: str, wait_for_navigation: bool = False,
    ) -> Dict[str, Any]:
        deadline = time.monotonic() + (3.0 if wait_for_navigation else 0.0)
        while True:
            target = self.client.cdp("Target.getTargetInfo", {"targetId": target_id}, browser=True)["targetInfo"]
            if target.get("targetId") != target_id:
                raise CDPError("Chrome returned a different cloud target.")
            url = target.get("url") or ""
            if url_within_base(url, configured_url):
                return target
            if url not in ("", "about:blank") or time.monotonic() >= deadline:
                raise CDPError("The selected tab is outside the configured cloud URL.")
            time.sleep(0.05)

    def status(self) -> Dict[str, Any]:
        from .web_win import get_web_state

        health = self.client.health()
        state: Dict[str, Any] = {"backend": "cloud", "transport": "chrome_cdp", **health}
        if health.get("attached"):
            state["web"] = get_web_state(self.client)
        return state

    def close(self) -> Dict[str, Any]:
        health = self.client.health()
        target_id = health.get("target_id")
        if not health.get("attached") or not target_id:
            return {"closed": False, "reason": "No cloud tab is attached."}
        configured_url = health.get("configured_url") or self.config.url
        try:
            self._verified_target(target_id, configured_url)
        except CDPError as exc:
            return {"closed": False, "reason": str(exc), "target_id": target_id}
        from .input_ctl import release_all

        release_all(self.client)
        result = self.client.cdp("Target.closeTarget", {"targetId": target_id}, browser=True)
        return {"closed": bool(result.get("success")), "target_id": target_id}

    def build(self) -> Dict[str, Any]:
        return {
            "backend": "chrome_cdp",
            "ready": True,
            "launch_command": "python3 azp.py cloud launch",
            "details": "The macOS cloud backend uses the installed Chrome browser and Python bridge.",
        }
