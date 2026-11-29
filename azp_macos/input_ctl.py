"""Web cloud game input controller via CDP Input domain + WellLink relative mouse events.

Empirically verified on https://azurpromilia.manjuu.com/cloudgame/play (WellLink WebRTC):
- CDP Input.dispatchKeyEvent works 100% in background (hasFocus=false).
- CDP Input.dispatchMouseEvent works 100% in background for clicks, drags, and scroll.
- Relative 3D camera rotation (turn) works 100% in background without Pointer Lock
  by dispatching chunked MouseEvent('mousemove', {movementX, movementY}) directly to
  <canvas id='WelinkGameVideo'>, clamped to WellLink's [-120, 120] per-event range.
"""

from __future__ import annotations

import json
import math
import time
from contextlib import ExitStack
from typing import Any, Dict, Optional, Sequence, Tuple

from .bridge import BridgeClient
from .coords import CanvasGeometry
from .web_win import CANVAS_SELECTOR_JS, get_canvas_geometry

# Key mapping: lowercase alias -> (key, code, windowsVirtualKeyCode)
KEY_MAP: Dict[str, Tuple[str, str, int]] = {
    "esc": ("Escape", "Escape", 27),
    "escape": ("Escape", "Escape", 27),
    "enter": ("Enter", "Enter", 13),
    "return": ("Enter", "Enter", 13),
    "space": (" ", "Space", 32),
    "tab": ("Tab", "Tab", 9),
    "backspace": ("Backspace", "Backspace", 8),
    "shift": ("Shift", "ShiftLeft", 16),
    "lshift": ("Shift", "ShiftLeft", 16),
    "rshift": ("Shift", "ShiftRight", 16),
    "ctrl": ("Control", "ControlLeft", 17),
    "lctrl": ("Control", "ControlLeft", 17),
    "alt": ("Alt", "AltLeft", 18),
    "lalt": ("Alt", "AltLeft", 18),
    "caps": ("CapsLock", "CapsLock", 20),
    "capslock": ("CapsLock", "CapsLock", 20),
    "up": ("ArrowUp", "ArrowUp", 38),
    "down": ("ArrowDown", "ArrowDown", 40),
    "left": ("ArrowLeft", "ArrowLeft", 37),
    "right": ("ArrowRight", "ArrowRight", 39),
    "arrowup": ("ArrowUp", "ArrowUp", 38),
    "arrowdown": ("ArrowDown", "ArrowDown", 40),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37),
    "arrowright": ("ArrowRight", "ArrowRight", 39),
    "tilde": ("`", "Backquote", 192),
    "`": ("`", "Backquote", 192),
    "-": ("-", "Minus", 189),
    "=": ("=", "Equal", 187),
}

for _ch in "abcdefghijklmnopqrstuvwxyz":
    KEY_MAP[_ch] = (_ch, f"Key{_ch.upper()}", ord(_ch.upper()))

for _d in "0123456789":
    KEY_MAP[_d] = (_d, f"Digit{_d}", ord(_d))

for _fn in range(1, 13):
    KEY_MAP[f"f{_fn}"] = (f"F{_fn}", f"F{_fn}", 111 + _fn)

BUTTON_MASK = {"left": 1, "right": 2, "middle": 4}


def resolve_key(name: str) -> Tuple[str, str, int]:
    norm = name.strip().lower()
    if norm in KEY_MAP:
        return KEY_MAP[norm]
    raise ValueError(f"Unknown key name: {name!r}")


def _set_sending_flag(client: BridgeClient, active: bool) -> None:
    try:
        client.eval(f"window.__azpSendingInput = {'true' if active else 'false'};")
    except Exception:
        pass


def key_down(client: BridgeClient, key: str, modifiers: int = 0) -> None:
    k, code, vk = resolve_key(key)
    client.cdp(
        "Input.dispatchKeyEvent",
        {
            "type": "rawKeyDown",
            "key": k,
            "code": code,
            "windowsVirtualKeyCode": vk,
            "modifiers": modifiers,
        },
    )


def key_up(client: BridgeClient, key: str, modifiers: int = 0) -> None:
    k, code, vk = resolve_key(key)
    client.cdp(
        "Input.dispatchKeyEvent",
        {
            "type": "keyUp",
            "key": k,
            "code": code,
            "windowsVirtualKeyCode": vk,
            "modifiers": modifiers,
        },
    )


def press_key(
    client: BridgeClient,
    key: str,
    hold: float = 0.06,
    repeat: int = 1,
    interval: float = 0.08,
) -> None:
    """Press and release a key via CDP Input.dispatchKeyEvent."""
    _set_sending_flag(client, True)
    try:
        for idx in range(max(1, repeat)):
            try:
                key_down(client, key)
                time.sleep(max(0.015, hold))
            finally:
                key_up(client, key)
            if idx + 1 < repeat:
                time.sleep(max(0.015, interval))
    finally:
        _set_sending_flag(client, False)


def hold_keys(client: BridgeClient, keys: Sequence[str], sec: float) -> None:
    """Hold a chord and release it when its duration ends or execution stops."""
    _set_sending_flag(client, True)
    with ExitStack() as cleanup:
        cleanup.callback(_set_sending_flag, client, False)
        for key in keys:
            cleanup.callback(key_up, client, key)
            key_down(client, key)
        time.sleep(max(0.0, sec))


def release_all(client: BridgeClient) -> Dict[str, Any]:
    """Release keys and buttons tracked by the persistent bridge."""
    return client.release_inputs()


def type_text(client: BridgeClient, text: str, char_delay: float = 0.0) -> None:
    """Insert Unicode text through Chrome without changing the system clipboard."""
    _set_sending_flag(client, True)
    try:
        if char_delay <= 0:
            client.cdp("Input.insertText", {"text": text})
            return
        for char in text:
            client.cdp("Input.insertText", {"text": char})
            time.sleep(char_delay)
    finally:
        _set_sending_flag(client, False)


def _resolve_css_point(
    client: BridgeClient,
    x: float,
    y: float,
    anchor: str = "auto",
    raw: bool = False,
    geom: Optional[CanvasGeometry] = None,
) -> Tuple[float, float, CanvasGeometry]:
    g = geom or get_canvas_geometry(client)
    if raw:
        vx, vy = g.canvas_to_css(x, y)
    else:
        vx, vy = g.ref_to_css(x, y, anchor=anchor)
    return vx, vy, g


def click(
    client: BridgeClient,
    x: float,
    y: float,
    button: str = "left",
    anchor: str = "auto",
    alt: bool = False,
    raw: bool = False,
    hold: float = 0.05,
    geom: Optional[CanvasGeometry] = None,
) -> Tuple[float, float]:
    """Click at 1920x1080 canonical coordinates (or raw canvas pixels when raw=True)."""
    vx, vy, _ = _resolve_css_point(client, x, y, anchor=anchor, raw=raw, geom=geom)
    btn = button.lower()
    bmask = BUTTON_MASK.get(btn, 1)
    mods = 1 if alt else 0  # CDP Alt modifier bit = 1

    _set_sending_flag(client, True)
    with ExitStack() as cleanup:
        cleanup.callback(_set_sending_flag, client, False)
        if alt:
            cleanup.callback(key_up, client, "alt", modifiers=0)
            key_down(client, "alt", modifiers=1)
            time.sleep(0.08)
        client.cdp("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": vx, "y": vy, "modifiers": mods})
        time.sleep(0.03)
        cleanup.callback(
            client.cdp,
            "Input.dispatchMouseEvent",
            {
                "type": "mouseReleased",
                "x": vx,
                "y": vy,
                "button": btn,
                "buttons": 0,
                "clickCount": 1,
                "modifiers": mods,
            },
        )
        client.cdp(
            "Input.dispatchMouseEvent",
            {
                "type": "mousePressed",
                "x": vx,
                "y": vy,
                "button": btn,
                "buttons": bmask,
                "clickCount": 1,
                "modifiers": mods,
            },
        )
        time.sleep(max(0.02, hold))
        if alt:
            time.sleep(0.05)
    return (vx, vy)


def drag(
    client: BridgeClient,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    duration: float = 0.35,
    steps: int = 16,
    button: str = "left",
    anchor: str = "center",
    raw: bool = False,
) -> None:
    """Drag smoothly between two coordinates (e.g., world map panning)."""
    geom = get_canvas_geometry(client)
    vx1, vy1, _ = _resolve_css_point(client, x1, y1, anchor=anchor, raw=raw, geom=geom)
    vx2, vy2, _ = _resolve_css_point(client, x2, y2, anchor=anchor, raw=raw, geom=geom)
    btn = button.lower()
    bmask = BUTTON_MASK.get(btn, 1)
    n = max(2, steps)
    dt = max(0.01, duration / n)

    _set_sending_flag(client, True)
    with ExitStack() as cleanup:
        cleanup.callback(_set_sending_flag, client, False)
        client.cdp("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": vx1, "y": vy1})
        time.sleep(0.02)
        release_event = {"type": "mouseReleased", "x": vx1, "y": vy1, "button": btn, "buttons": 0, "clickCount": 1}
        cleanup.callback(client.cdp, "Input.dispatchMouseEvent", release_event)
        client.cdp(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "x": vx1, "y": vy1, "button": btn, "buttons": bmask, "clickCount": 1},
        )
        for i in range(1, n + 1):
            t = i / n
            cx = vx1 + (vx2 - vx1) * t
            cy = vy1 + (vy2 - vy1) * t
            release_event.update(x=cx, y=cy)
            client.cdp(
                "Input.dispatchMouseEvent",
                {"type": "mouseMoved", "x": cx, "y": cy, "button": btn, "buttons": bmask},
            )
            time.sleep(dt)


def scroll(
    client: BridgeClient,
    delta: int,
    at: Optional[Tuple[float, float]] = None,
    anchor: str = "center",
    raw: bool = False,
) -> None:
    """Send mouse wheel scroll (+delta scrolls up/zoom-in, -delta scrolls down/zoom-out)."""
    geom = get_canvas_geometry(client)
    if at is not None:
        vx, vy, _ = _resolve_css_point(client, at[0], at[1], anchor=anchor, raw=raw, geom=geom)
    else:
        vx, vy = geom.rect_x + geom.rect_w * 0.5, geom.rect_y + geom.rect_h * 0.5

    # CDP mouseWheel uses negative deltaY for scrolling up (wheelDelta > 0)
    cdp_delta_y = -float(delta)
    client.cdp("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": vx, "y": vy})
    time.sleep(0.02)
    client.cdp(
        "Input.dispatchMouseEvent",
        {
            "type": "mouseWheel",
            "x": vx,
            "y": vy,
            "deltaX": 0.0,
            "deltaY": cdp_delta_y,
        },
    )


def turn(
    client: BridgeClient,
    dx: float,
    dy: float = 0.0,
    steps: Optional[int] = None,
    step_ms: int = 16,
) -> Dict[str, float]:
    """Rotate 3D camera smoothly in the background via relative MouseEvent(movementX, movementY).

    WellLink clamps each single mousemove event's movementX/Y to [-127, 127], so we
    chunk total (dx, dy) into smooth steps <= 60px at ~60Hz.
    """
    max_delta = max(abs(dx), abs(dy))
    if max_delta < 1e-3:
        return {"dx": 0.0, "dy": 0.0, "steps": 0}

    min_steps = max(1, int(math.ceil(max_delta / 60.0)))
    n_steps = max(min_steps, int(steps) if steps is not None else max(8, min_steps))
    sx = dx / n_steps
    sy = dy / n_steps

    # Accumulate fractional remainders so integer movementX/Y sum equals exact (dx, dy)
    moves = []
    acc_x = 0.0
    acc_y = 0.0
    for _ in range(n_steps):
        acc_x += sx
        acc_y += sy
        ix = int(round(acc_x))
        iy = int(round(acc_y))
        acc_x -= ix
        acc_y -= iy
        if ix != 0 or iy != 0:
            moves.append([ix, iy])

    moves_json = json.dumps(moves)
    js = f"""(async () => {{
      const cv = {CANVAS_SELECTOR_JS};
      if (!cv) throw new Error("Canvas not found");
      const r = cv.getBoundingClientRect();
      const cx = r.left + r.width * 0.5;
      const cy = r.top + r.height * 0.5;
      const moves = {moves_json};
      for (const [mx, my] of moves) {{
        cv.dispatchEvent(new MouseEvent("mousemove", {{
          bubbles: true, cancelable: true,
          clientX: cx, clientY: cy,
          movementX: mx, movementY: my
        }}));
        await new Promise(res => setTimeout(res, {int(step_ms)}));
      }}
      return moves.length;
    }})()"""
    sent = client.eval(js, await_promise=True, timeout=max(10.0, n_steps * step_ms / 1000.0 + 5.0))
    return {"dx": float(dx), "dy": float(dy), "steps": int(sent or 0)}


def click_dom_text(client: BridgeClient, text: str) -> Dict[str, Any]:
    """Click the smallest/most-specific visible web DOM element matching `text`."""
    needle = json.dumps(text)
    js = f"""(() => {{
      const needle = {needle};
      const els = Array.from(document.querySelectorAll("button, [role=button], a, div, span"));
      const matches = [];
      for (const el of els) {{
        const t = (el.innerText || "").trim();
        if (!t || !t.includes(needle) || t.length > 60) continue;
        const r = el.getBoundingClientRect();
        if (r.width < 10 || r.height < 10) continue;
        matches.push({{el, t, r, exact: t === needle, area: r.width * r.height, isBtn: el.tagName === "BUTTON" || el.getAttribute("role") === "button"}});
      }}
      if (!matches.length) return {{clicked: false, text: needle}};
      matches.sort((a, b) => (b.exact - a.exact) || (b.isBtn - a.isBtn) || (a.area - b.area));
      const best = matches[0];
      best.el.click();
      return {{clicked: true, text: best.t, x: +(best.r.x + best.r.width/2).toFixed(1), y: +(best.r.y + best.r.height/2).toFixed(1)}};
    }})()"""
    return client.eval(js)
