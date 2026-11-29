"""Web cloud game window inspection, in-browser compressed capture, and window resizing via CDP."""

from __future__ import annotations

import base64
import ctypes
import re
import subprocess
import sys
import time
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw

from .bridge import BridgeClient
from .coords import CanvasGeometry

CANVAS_SELECTOR_JS = (
    'document.getElementById("WelinkGameVideo") || '
    'Array.from(document.querySelectorAll("video")).filter(v=>v.videoWidth>0 && v.videoHeight>0)'
    '.sort((a,b)=>(b.videoWidth*b.videoHeight)-(a.videoWidth*a.videoHeight))[0] || '
    'Array.from(document.querySelectorAll("canvas")).sort((a,b)=>(b.width*b.height)-(a.width*a.height))[0]'
)

# Empirically benchmarked defaults:
# - Native 1920x886 JPEG q=0.78 -> ~27ms / ~224KB (crisp for OCR & template matching)
# - Scaled 0.67 (~1280px) JPEG q=0.78 -> ~17ms / ~128KB (12.5x faster & 22x smaller than PNG!)
DEFAULT_CV_QUALITY = 0.78
DEFAULT_SNAP_SCALE = 0.67
DEFAULT_SNAP_QUALITY = 0.78


def get_web_state(client: BridgeClient) -> Dict[str, Any]:
    """Inspect live cloud game canvas geometry, cursor mode, focus, latency, and web overlays."""
    health = client.health()
    js = f"""(() => {{
      const cv = {CANVAS_SELECTOR_JS};
      let canvasInfo = null;
      if (cv) {{
        const r = cv.getBoundingClientRect();
        const cs = getComputedStyle(cv);
        canvasInfo = {{
          id: cv.id || "",
          width: cv.videoWidth || cv.width,
          height: cv.videoHeight || cv.height,
          rect: {{x: r.x, y: r.y, w: r.width, h: r.height}},
          cursor: cs.cursor ? cs.cursor.slice(0, 48) : "",
          cursor_mode: cs.cursor === "none" ? "locked" : "ui",
        }};
      }}
      const bodyText = (document.body.innerText || "").trim();
      const latMatch = bodyText.match(/延迟[：:]\\s*(\\d+)\\s*ms/i);
      const userIdle = window.__azpLastUserTs ? (Date.now() - window.__azpLastUserTs) / 1000.0 : null;
      const modalBtns = Array.from(document.querySelectorAll("button, [role=button]"))
        .map(b => {{
          const r = b.getBoundingClientRect();
          return {{text: (b.innerText || "").trim().slice(0, 40), w: Math.round(r.width), h: Math.round(r.height)}};
        }})
        .filter(b => b.w > 10 && b.h > 10 && b.text.length > 0);
      return {{
        url: location.href,
        title: document.title,
        visibility: document.visibilityState,
        has_focus: document.hasFocus(),
        pointer_lock: !!(document.pointerLockElement),
        fullscreen: !!(document.fullscreenElement),
        viewport: {{w: window.innerWidth, h: window.innerHeight, dpr: window.devicePixelRatio || 1}},
        canvas: canvasInfo,
        latency_ms: latMatch ? parseInt(latMatch[1], 10) : null,
        welink_version: window.WelinkCloudGameVersion || null,
        user_idle_sec: userIdle !== null ? +userIdle.toFixed(1) : null,
        visible_dom_buttons: modalBtns.slice(0, 12),
      }};
    }})()"""
    page = client.eval(js)
    page["bridge"] = {
        "ok": health.get("ok"),
        "attached": health.get("attached"),
        "uptime_sec": health.get("uptime_sec"),
        "pid": health.get("pid"),
    }
    page["focus_emulated"] = True
    page["system_idle_sec"] = system_user_idle_sec()
    page["physically_foreground"] = is_game_foreground(client, page=page)
    return page


def get_canvas_geometry(client: BridgeClient) -> CanvasGeometry:
    """Return current <canvas> pixel dimensions and CSS bounding rect."""
    info = client.eval(
        f"""(() => {{
      const cv = {CANVAS_SELECTOR_JS};
      if (!cv) return null;
      const r = cv.getBoundingClientRect();
      return {{w: cv.videoWidth || cv.width, h: cv.videoHeight || cv.height, rx: r.x, ry: r.y, rw: r.width, rh: r.height, dpr: window.devicePixelRatio || 1}};
    }})()"""
    )
    if not info or not info.get("w") or not info.get("h") or not info.get("rw") or not info.get("rh"):
        raise RuntimeError("Cloud game <canvas id='WelinkGameVideo'> not found or has zero size.")
    return CanvasGeometry(
        width=int(info["w"]),
        height=int(info["h"]),
        rect_x=float(info["rx"]),
        rect_y=float(info["ry"]),
        rect_w=float(info["rw"]),
        rect_h=float(info["rh"]),
        dpr=float(info.get("dpr", 1.0)),
    )


def focus_tab(client: BridgeClient) -> Dict[str, Any]:
    """Bring the cloud game tab to front inside Chrome (rarely needed)."""
    client.cdp("Page.bringToFront")
    client.eval(f"(() => {{ const cv = {CANVAS_SELECTOR_JS}; if (cv && cv.focus) cv.focus(); }})()")
    return {"focused_tab": True}


def resize_chrome_window(client: BridgeClient, viewport_w: int = 1280, viewport_h: int = 720) -> Dict[str, Any]:
    """Resize the Chrome window so its inner viewport approximates (viewport_w, viewport_h) (e.g. 16:9).

    Uses CDP Browser.getWindowForTarget + Browser.setWindowBounds without stealing focus.
    """
    health = client.health()
    tid = health.get("target_id")
    if not tid:
        raise RuntimeError("No attached target_id to resize.")

    win = client.cdp("Browser.getWindowForTarget", {"targetId": tid}, browser=True)
    win_id = win["windowId"]
    cur_bounds = win["bounds"]
    vp = client.eval("({w: window.innerWidth, h: window.innerHeight})")

    chrome_dw = max(0, int(cur_bounds.get("width", viewport_w)) - int(vp["w"]))
    chrome_dh = max(0, int(cur_bounds.get("height", viewport_h)) - int(vp["h"]))
    target_w = int(viewport_w) + chrome_dw
    target_h = int(viewport_h) + chrome_dh

    # Exit maximized/fullscreen if needed before resizing
    if cur_bounds.get("windowState") not in ("normal", None):
        client.cdp("Browser.setWindowBounds", {"windowId": win_id, "bounds": {"windowState": "normal"}}, browser=True)

    client.cdp(
        "Browser.setWindowBounds",
        {"windowId": win_id, "bounds": {"width": target_w, "height": target_h, "windowState": "normal"}},
        browser=True,
    )
    new_vp = client.eval("({w: window.innerWidth, h: window.innerHeight})")
    return {
        "window_id": win_id,
        "requested_viewport": [viewport_w, viewport_h],
        "window_bounds": [target_w, target_h],
        "actual_viewport": [new_vp["w"], new_vp["h"]],
        "aspect": round(new_vp["w"] / max(1, new_vp["h"]), 4),
    }


def capture_canvas_pil(
    client: BridgeClient,
    fmt: str = "jpeg",
    quality: float = DEFAULT_CV_QUALITY,
    scale: float = 1.0,
) -> Tuple[Image.Image, CanvasGeometry]:
    """Capture a pure game frame directly from <canvas id='WelinkGameVideo'> (works in background).

    When `scale < 1.0`, downscaling & JPEG encoding happen INSIDE Chrome on a reusable
    offscreen canvas before base64 transport (~17ms / ~128KB at scale=0.67, q=0.78).
    """
    mime = "image/png" if fmt == "png" else "image/jpeg"
    q_arg = "" if fmt == "png" else f", {float(quality):.2f}"
    sc = max(0.1, min(1.0, float(scale)))
    res = client.eval(
        f"""(() => {{
      const cv = {CANVAS_SELECTOR_JS};
      if (!cv) return null;
      const r = cv.getBoundingClientRect();
      const sourceW = cv.videoWidth || cv.width;
      const sourceH = cv.videoHeight || cv.height;
      if (!sourceW || !sourceH) return null;
      let data;
      try {{
      if ({sc:.4f} >= 0.999 && typeof cv.toDataURL === "function") {{
        data = cv.toDataURL("{mime}"{q_arg});
      }} else {{
        const dw = Math.max(1, Math.round(sourceW * {sc:.4f}));
        const dh = Math.max(1, Math.round(sourceH * {sc:.4f}));
        let tmp = window.__azpScaleCv || (window.__azpScaleCv = document.createElement("canvas"));
        if (tmp.width !== dw || tmp.height !== dh) {{ tmp.width = dw; tmp.height = dh; }}
        const ctx = tmp.getContext("2d");
        if (ctx) {{
          ctx.drawImage(cv, 0, 0, dw, dh);
          data = tmp.toDataURL("{mime}"{q_arg});
        }} else {{
          data = null;
        }}
      }}
      }} catch (error) {{
        if (error.name !== "SecurityError") throw error;
        data = null;
      }}
      return {{
        w: sourceW, h: sourceH,
        rx: r.x, ry: r.y, rw: r.width, rh: r.height,
        dpr: window.devicePixelRatio || 1,
        data: data
      }};
    }})()"""
    )
    if not res or not res.get("data"):
        params: Dict[str, Any] = {"format": "png" if fmt == "png" else "jpeg"}
        if fmt != "png":
            params["quality"] = max(0, min(100, int(round(quality * 100))))
        if res and res.get("rw", 0) > 0 and res.get("rh", 0) > 0:
            params["clip"] = {"x": res["rx"], "y": res["ry"], "width": res["rw"], "height": res["rh"], "scale": 1}
        shot = client.cdp("Page.captureScreenshot", params)
        raw = base64.b64decode(shot["data"])
        img = Image.open(BytesIO(raw)).convert("RGB")
        if res:
            geom = CanvasGeometry(
                int(res["w"]), int(res["h"]), float(res["rx"]), float(res["ry"]),
                float(res["rw"]), float(res["rh"]), float(res.get("dpr", 1)),
            )
        else:
            geom = CanvasGeometry(img.width, img.height, 0, 0, img.width, img.height)
        size = (max(1, round(geom.width * sc)), max(1, round(geom.height * sc)))
        if img.size != size:
            img = img.resize(size, Image.LANCZOS)
        return img, geom

    raw = base64.b64decode(res["data"].split(",", 1)[1])
    img = Image.open(BytesIO(raw)).convert("RGB")
    geom = CanvasGeometry(
        width=int(res["w"]),
        height=int(res["h"]),
        rect_x=float(res["rx"]),
        rect_y=float(res["ry"]),
        rect_w=float(res["rw"]),
        rect_h=float(res["rh"]),
        dpr=float(res.get("dpr", 1.0)),
    )
    return img, geom


def capture_canvas_np(
    client: BridgeClient,
    quality: float = DEFAULT_CV_QUALITY,
    scale: float = 1.0,
) -> Tuple[np.ndarray, CanvasGeometry]:
    img, geom = capture_canvas_pil(client, fmt="jpeg", quality=quality, scale=scale)
    return np.array(img), geom


def capture_page_pil(client: BridgeClient, fmt: str = "jpeg", quality: int = 78) -> Image.Image:
    """Capture full Chrome viewport including web DOM overlays (login/queue/AFK modals)."""
    params: Dict[str, Any] = {"format": fmt}
    if fmt != "png":
        params["quality"] = int(quality)
    shot = client.cdp("Page.captureScreenshot", params)
    raw = base64.b64decode(shot["data"])
    return Image.open(BytesIO(raw)).convert("RGB")


def capture_roi_np(
    client: BridgeClient,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    quality: float = 0.78,
) -> np.ndarray:
    """Ultra-fast (~6ms / ~150Hz) ROI crop directly from <canvas id='WelinkGameVideo'>."""
    ix1, iy1 = int(x1), int(y1)
    rw = max(1, int(x2 - x1))
    rh = max(1, int(y2 - y1))
    res = client.eval(
        f"""(() => {{
      const src = {CANVAS_SELECTOR_JS};
      if (!src) return null;
      const r = src.getBoundingClientRect();
      const sourceW = src.videoWidth || src.width;
      const sourceH = src.videoHeight || src.height;
      if (!sourceW || !sourceH) return null;
      let data = null;
      try {{
        let tmp = window.__azpRoiCanvas || (window.__azpRoiCanvas = document.createElement("canvas"));
        if (tmp.width !== {rw} || tmp.height !== {rh}) {{ tmp.width = {rw}; tmp.height = {rh}; }}
        const ctx = tmp.getContext("2d");
        if (ctx) {{
          ctx.drawImage(src, {ix1}, {iy1}, {rw}, {rh}, 0, 0, {rw}, {rh});
          data = tmp.toDataURL("image/jpeg", {quality:.2f});
        }}
      }} catch (error) {{
        if (error.name !== "SecurityError") throw error;
        data = null;
      }}
      return {{
        w: sourceW, h: sourceH,
        rx: r.x, ry: r.y, rw: r.width, rh: r.height,
        dpr: window.devicePixelRatio || 1,
        data: data
      }};
    }})()"""
    )
    if not res or int(res.get("w", 0)) <= 0 or int(res.get("h", 0)) <= 0:
        raise RuntimeError("Failed to capture ROI from WelinkGameVideo canvas (missing or zero size).")
    if res.get("data"):
        raw = base64.b64decode(res["data"].split(",", 1)[1])
        return np.array(Image.open(BytesIO(raw)).convert("RGB"))

    params: Dict[str, Any] = {
        "format": "jpeg",
        "quality": max(0, min(100, int(round(quality * 100)))),
    }
    if res.get("rw", 0) > 0 and res.get("rh", 0) > 0:
        params["clip"] = {"x": res["rx"], "y": res["ry"], "width": res["rw"], "height": res["rh"], "scale": 1}
    shot = client.cdp("Page.captureScreenshot", params)
    raw = base64.b64decode(shot["data"])
    img = Image.open(BytesIO(raw)).convert("RGB")
    source_size = (int(res["w"]), int(res["h"]))
    if img.size != source_size:
        img = img.resize(source_size, Image.LANCZOS)
    return np.array(img.crop((ix1, iy1, ix1 + rw, iy1 + rh)))


def draw_grid(img: Image.Image, step: int = 160, ref_w: Optional[int] = None, ref_h: Optional[int] = None) -> Image.Image:
    """Overlay a labeled coordinate grid on a copy of the image."""
    out = img.copy()
    draw = ImageDraw.Draw(out)
    w, h = out.size
    sx = (ref_w / float(w)) if ref_w else 1.0
    sy = (ref_h / float(h)) if ref_h else 1.0
    max_x = ref_w or w
    max_y = ref_h or h
    for gx in range(0, max_x, step):
        px = int(round(gx / sx))
        draw.line([(px, 0), (px, h)], fill=(255, 255, 0), width=1)
        draw.rectangle([(px + 2, 2), (px + 42, 18)], fill=(0, 0, 0))
        draw.text((px + 4, 4), str(gx), fill=(255, 255, 0))
    for gy in range(0, max_y, step):
        py = int(round(gy / sy))
        draw.line([(0, py), (w, py)], fill=(255, 255, 0), width=1)
        draw.rectangle([(2, py + 2), (42, py + 18)], fill=(0, 0, 0))
        draw.text((4, py + 4), str(gy), fill=(255, 255, 0))
    return out


def save_snapshot(
    img: Image.Image,
    out_path: str,
    grid: bool = False,
    grid_step: int = 160,
    roi: Optional[Tuple[int, int, int, int]] = None,
    scale: float = 1.0,
    quality: int = 78,
    ref_size: Optional[Tuple[int, int]] = None,
) -> Path:
    """Optionally crop/grid/scale and save an image to disk (compressed JPEG by default)."""
    work = img
    if roi is not None:
        x1, y1, x2, y2 = roi
        work = work.crop((x1, y1, x2, y2))
    if scale != 1.0 and scale > 0:
        nw = max(1, int(round(work.width * scale)))
        nh = max(1, int(round(work.height * scale)))
        work = work.resize((nw, nh), Image.LANCZOS)
    if grid:
        rw, rh = ref_size if ref_size else (work.width, work.height)
        work = draw_grid(work, step=grid_step, ref_w=rw, ref_h=rh)
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.suffix.lower() in (".jpg", ".jpeg"):
        work.save(p, format="JPEG", quality=int(quality), optimize=True)
    else:
        work.save(p)
    return p


def install_user_activity_tracker(client: BridgeClient) -> None:
    """Install a lightweight listener tracking real user mouse/keyboard input for coop mode."""
    client.eval(
        """(() => {
      if (window.__azpActivityInstalled) return true;
      window.__azpActivityInstalled = true;
      window.__azpLastUserTs = 0;
      const bump = (e) => {
        if (e.isTrusted && document.hasFocus() && !window.__azpSendingInput) {
          window.__azpLastUserTs = Date.now();
        }
      };
      window.addEventListener("keydown", bump, true);
      window.addEventListener("mousedown", bump, true);
      window.addEventListener("wheel", bump, true);
      return true;
    })()"""
    )


def get_user_idle_sec(client: BridgeClient) -> float:
    """Return real user idle time, using macOS HID state when available."""
    system_idle = system_user_idle_sec()
    if system_idle is not None:
        return system_idle
    install_user_activity_tracker(client)
    val = client.eval(
        """(() => {
      if (!document.hasFocus()) return 9999.0;
      if (!window.__azpLastUserTs) return 9999.0;
      return (Date.now() - window.__azpLastUserTs) / 1000.0;
    })()"""
    )
    return float(val if val is not None else 9999.0)


@lru_cache(maxsize=1)
def _system_idle_function() -> Any:
    if sys.platform != "darwin":
        return None
    try:
        core_graphics = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        function = core_graphics.CGEventSourceSecondsSinceLastEventType
        function.argtypes = (ctypes.c_int32, ctypes.c_uint32)
        function.restype = ctypes.c_double
        return function
    except (OSError, AttributeError):
        return None


def system_user_idle_sec() -> Optional[float]:
    """Read real macOS HID idle time independently of Chrome's focus emulation."""
    function = _system_idle_function()
    if function is None:
        return None
    # kCGEventSourceStateHIDSystemState, kCGAnyInputEventType.
    return max(0.0, float(function(1, 0xFFFFFFFF)))


_front_app_cache: Tuple[float, Optional[str]] = (float("-inf"), None)


def frontmost_bundle_id() -> Optional[str]:
    """Read the macOS front app through Launch Services without Automation access."""
    global _front_app_cache
    now = time.monotonic()
    if now - _front_app_cache[0] < 0.25:
        return _front_app_cache[1]
    bundle_id = None
    if sys.platform == "darwin":
        try:
            front = subprocess.run(
                ["/usr/bin/lsappinfo", "front"], capture_output=True, text=True,
                check=True, timeout=1.0,
            ).stdout.strip()
            details = subprocess.run(
                ["/usr/bin/lsappinfo", "info", "-only", "bundleID", front],
                capture_output=True, text=True, check=True, timeout=1.0,
            ).stdout
            match = re.search(r'"CFBundleIdentifier"\s*=\s*"([^\"]+)"', details)
            if match:
                bundle_id = match.group(1)
        except (OSError, subprocess.SubprocessError):
            pass
    _front_app_cache = (now, bundle_id)
    return bundle_id


def is_game_foreground(client: BridgeClient, page: Optional[Dict[str, Any]] = None) -> bool:
    """Check physical foreground state independently of CDP focus emulation."""
    state = page or client.eval("({visibility: document.visibilityState, has_focus: document.hasFocus()})")
    if state.get("visibility") != "visible":
        return False
    if sys.platform == "darwin":
        bundle_id = frontmost_bundle_id()
        if bundle_id is not None:
            return bundle_id in {
                "com.google.Chrome", "com.google.Chrome.canary", "org.chromium.Chromium",
                "com.microsoft.edgemac", "com.brave.Browser",
            }
    return bool(state.get("has_focus"))
