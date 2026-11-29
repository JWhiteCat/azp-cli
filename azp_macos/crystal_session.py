"""Bring an official cloud-game session to a playable screen for crystal runs."""

from __future__ import annotations

import re
import time
from typing import Callable
from urllib.parse import urlsplit

from . import input_ctl, ocr_tpl, vision, web_win
from .bridge import BridgeClient
from .cdp_ws import CDPError

LOGIN_RESTORE_GRACE = 5.0

_DOM_CONTROLS_JS = """
      const selector = 'button,[role=button],a,div,span';
      const visible = el => {
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 10 && r.height > 10 && s.visibility !== 'hidden'
          && s.display !== 'none' && Number(s.opacity) > 0;
      };
      const exposed = el => {
        const control = el.closest('button,[role=button],a') || el;
        if (!visible(control) || control.disabled || control.getAttribute('aria-disabled') === 'true') return false;
        const r = el.getBoundingClientRect();
        const x = r.left + r.width / 2, y = r.top + r.height / 2;
        if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) return false;
        const top = document.elementFromPoint(x, y);
        return !!top && control.contains(top);
      };
"""


def is_official_game_url(url: str) -> bool:
    """Accept the official game paths and their descendants."""
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https"
        and parsed.netloc.lower() == "azurpromilia.manjuu.com"
        and any(parsed.path.rstrip("/") == path or parsed.path.startswith(path + "/")
                for path in ("/cloudgame", "/cloud"))
    )


def _verify_target(client: BridgeClient) -> bool:
    health = client.health()
    if not health.get("ok") or not health.get("attached") or not health.get("target_id"):
        return False
    configured = health.get("configured_url")
    if configured and not is_official_game_url(configured):
        return False
    target = client.cdp("Target.getTargetInfo", {"targetId": health["target_id"]}, browser=True)["targetInfo"]
    return target.get("targetId") == health["target_id"] and is_official_game_url(target.get("url", ""))


def _lobby_state(client: BridgeClient) -> dict:
    return client.eval("(() => {" + _DOM_CONTROLS_JS + """
      const elements = Array.from(document.querySelectorAll(selector)).filter(visible);
      const labels = elements.map(el => (el.innerText || '').trim()).filter(t => t.length < 80);
      return {text: (document.body.innerText || '').slice(0, 12000),
              start: elements.some(el => (el.innerText || '').trim() === '开始游戏' && exposed(el)),
              login: labels.includes('登录')};
    })()""")


def _start_lobby(client: BridgeClient) -> bool:
    # Exact text and a location check keep the action tied to the cloud launcher.
    return bool(client.eval("(() => {" + _DOM_CONTROLS_JS + """
      if (location.protocol !== 'https:' || location.hostname !== 'azurpromilia.manjuu.com') return false;
      const candidates = Array.from(document.querySelectorAll(selector))
        .filter(el => (el.innerText || '').trim() === '开始游戏' && visible(el) && exposed(el))
        .map(el => ({el, r: el.getBoundingClientRect(), s: getComputedStyle(el)}))
        .sort((a,b) => a.r.width*a.r.height-b.r.width*b.r.height);
      if (!candidates.length) return false;
      candidates[0].el.click();
      return true;
    })()"""))


def _dismiss_idle_disconnect(client: BridgeClient) -> bool:
    return bool(client.eval("(() => {" + _DOM_CONTROLS_JS + """
      if (location.protocol !== 'https:' || location.hostname !== 'azurpromilia.manjuu.com') return false;
      const buttons = Array.from(document.querySelectorAll(selector))
        .filter(el => /^(确认|确定)$/.test((el.innerText || '').trim()) && visible(el) && exposed(el));
      for (const button of buttons) {
        let container = button.parentElement;
        for (let depth=0; container && container !== document.body && depth<6; depth++,container=container.parentElement) {
          const text = (container.innerText || '').trim();
          if (text.length > 600) break;
          if (/1020/.test(text) && /(长时间|未操作|无操作|挂机)/.test(text)
              && /(断开|连接|离开|结束)/.test(text) && !/(支付|充值|购买|续费|消耗|领取)/.test(text)) {
            button.click();
            return true;
          }
        }
      }
      return false;
    })()"""))


def ensure_game(client: BridgeClient, launch_callback: Callable[[], object], timeout: float = 120.0) -> None:
    """Reuse a game or commission screen, or start the official cloud session.

    ``launch_callback`` creates or upgrades the official browser bridge. An
    already attached game keeps its window size and focus. Only the launcher
    button and the title-screen start label receive startup input.
    """
    if timeout <= 0:
        raise ValueError("Game startup timeout must be positive.")
    try:
        attached = _verify_target(client)
    except CDPError:
        attached = False
    if not attached:
        launch_callback()
    if not _verify_target(client):
        raise RuntimeError("Start the official cloud game and connect its Chrome debugging session.")

    deadline = time.monotonic() + timeout
    last_start = float("-inf")
    login_seen = None
    title_clicked = False
    while time.monotonic() < deadline:
        if not _verify_target(client):
            raise RuntimeError("The game tab changed. Reopen the official cloud game and retry.")
        page = web_win.get_web_state(client)
        if not is_official_game_url(page.get("url", "")):
            raise RuntimeError("The game tab changed. Reopen the official cloud game and retry.")
        lobby = _lobby_state(client)
        body_text = lobby.get("text", "")
        if any(word in body_text for word in ("时长不足", "免费时长已用完", "维护中", "正在维护")):
            raise RuntimeError("The cloud game reports unavailable play time or maintenance. Check its page in Chrome.")
        if any(word in body_text for word in ("扫码登录", "验证码登录", "请输入验证码", "发送验证码", "请先登录")):
            raise RuntimeError("Log in to the official cloud game in Chrome, then rerun the command.")
        if re.search(r"正在排队|排队中|当前排队|排队人数|前方还有\s*\d+\s*人", body_text):
            time.sleep(1.0)
            continue
        if "1020" in body_text and any(word in body_text for word in ("长时间", "未操作", "无操作", "挂机")):
            _dismiss_idle_disconnect(client)
            time.sleep(1.0)
            continue
        if not page.get("canvas"):
            if lobby.get("start"):
                login_seen = None
                if time.monotonic() - last_start >= 5.0:
                    if _start_lobby(client):
                        last_start = time.monotonic()
            elif lobby.get("login"):
                now = time.monotonic()
                if login_seen is None:
                    login_seen = now
                if now - login_seen >= LOGIN_RESTORE_GRACE:
                    raise RuntimeError("Log in to the official cloud game in Chrome, then rerun the command.")
            else:
                login_seen = None
            time.sleep(1.0)
            continue

        image, geometry = web_win.capture_canvas_pil(client)
        text = ocr_tpl.ocr_roi(image)
        title = next((item for item in text["items"]
                      if re.sub(r"\s+", "", item["text"]) == "开始旅程"), None)
        if title is not None:
            if not title_clicked:
                if not _verify_target(client):
                    raise RuntimeError("The game tab changed before startup.")
                input_ctl.click(client, *title["center"], anchor="stretch", geom=geometry)
                title_clicked = True
            time.sleep(1.0)
            continue
        if any(word in text.get("joined", "") for word in ("验证码登录", "扫码登录", "请先登录")):
            raise RuntimeError("Complete the game login in Chrome, then rerun the command.")
        loading, _ = vision.is_loading_screen(image, geometry)
        if not loading:
            return
        time.sleep(1.0)
    raise RuntimeError("Timed out waiting for the cloud game. Check its queue, connection, or login screen in Chrome.")
