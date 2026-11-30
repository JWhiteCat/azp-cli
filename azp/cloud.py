"""Built-in WebView2 CloudShell (`azp-cloud.exe`) backend for AzurPromilia (蓝色星原：旅谣).

Provides zero-focus-hijack background automation over the native Windows CloudShell
window (`Azp.CloudShell`):
- Background screenshot capture via Win32 `PrintWindow(..., PW_RENDERFULLCONTENT)`.
- Background mouse, scroll, keyboard, text, and relative 3D camera input via
  `PostMessageW` (bridged to WebView2 CDP by `CloudShell/src/InputBridge.cpp`).
- Proportional coordinate scaling from canonical 1920x1080 logical coordinates
  (or normalized 0..1 coordinates) to the physical CloudShell client size (default 1280x720).
- Detached process launch, reuse, graceful `WM_CLOSE` shutdown, and URL preset resolution.

Pure protocol packing lives in :mod:`azp.cloud_protocol`; pure config & preset resolution
lives in :mod:`azp.cloud_config`. All public protocol and config symbols are re-exported
here for backwards compatibility.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import time
from contextlib import contextmanager
from typing import Callable, Dict, Iterable, Iterator, Optional, Tuple, Union

from PIL import Image

from .backend import get_active_backend, set_active_backend, use_backend
from .cloud_config import (
    DEFAULT_CAMERA_PX_PER_DEG,
    DEFAULT_HEIGHT,
    DEFAULT_REL_STEP_DELAY,
    DEFAULT_TITLE,
    DEFAULT_URL,
    DEFAULT_URL_PRESET,
    DEFAULT_WIDTH,
    EXE_CANDIDATE_RELPATHS,
    LOGICAL_HEIGHT,
    LOGICAL_WIDTH,
    ROOT_DIR,
    URL_PRESETS,
    WINDOW_CLASS,
    CloudConfig,
    find_cloud_exe,
    normalize_backend_name,
    resolve_url,
)
from .cloud_protocol import (
    DEFAULT_MAX_REL_STEP,
    EXTENDED_VKS,
    KEY_NAME_TO_VK,
    KF_EXTENDED_LPARAM_BIT,
    KF_KEYUP_LPARAM_BITS,
    MK_CONTROL,
    MK_LBUTTON,
    MK_MBUTTON,
    MK_RBUTTON,
    MK_SHIFT,
    MK_XBUTTON1,
    MK_XBUTTON2,
    MOUSE_BUTTON_SPECS,
    WHEEL_DELTA,
    WM_APP,
    WM_APP_SET_HIDE_FLOATING_BALL,
    WM_CHAR,
    WM_CLOSE,
    WM_KEYDOWN,
    WM_KEYUP,
    WM_LBUTTONDOWN,
    WM_LBUTTONUP,
    WM_MBUTTONDOWN,
    WM_MBUTTONUP,
    WM_MOUSEHWHEEL,
    WM_MOUSEMOVE,
    WM_MOUSEWHEEL,
    WM_RBUTTONDOWN,
    WM_RBUTTONUP,
    WM_XBUTTONDOWN,
    WM_XBUTTONUP,
    XBUTTON1,
    XBUTTON2,
    batch_relative_deltas,
    encode_utf16_units,
    make_key_lparam,
    make_lparam,
    make_wheel_wparam,
    resolve_vk,
    unpack_lparam,
)
from .vision import postprocess_capture
from .win import GameWindow, capture_background, find_game_window

# Process creation flags for detached CloudShell launch
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000

_WPARAM_MASK = (1 << (ctypes.sizeof(ctypes.c_size_t) * 8)) - 1
_POST_MESSAGE_W = None


def get_active_cloud_backend() -> Optional["CloudBackend"]:
    """Return the process-wide active CloudBackend, or None when running in pc mode."""
    return get_active_backend()  # type: ignore[return-value]


def set_active_cloud_backend(backend: Optional["CloudBackend"]) -> None:
    """Set or clear the process-wide active CloudBackend."""
    set_active_backend(backend)


@contextmanager
def use_cloud_backend(backend: Optional["CloudBackend"]) -> Iterator[Optional["CloudBackend"]]:
    """Temporarily activate a CloudBackend within a context block."""
    with use_backend(backend) as active:
        yield active  # type: ignore[misc]


# Concise aliases wired to azp.backend
get_cloud_backend = get_active_cloud_backend
set_cloud_backend = set_active_cloud_backend


def _get_post_message_w():
    """One-time signature initialization for `user32.PostMessageW` (outside hot path)."""
    global _POST_MESSAGE_W
    if _POST_MESSAGE_W is None:
        fn = ctypes.windll.user32.PostMessageW
        fn.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        fn.restype = ctypes.c_int
        _POST_MESSAGE_W = fn
    return _POST_MESSAGE_W


def _default_post_message(hwnd: int, msg: int, wparam: int, lparam: int) -> bool:
    post_message_w = _get_post_message_w()
    # Mask to pointer-width unsigned / signed safely
    wp = int(wparam) & _WPARAM_MASK
    lp = ctypes.c_ssize_t(int(lparam)).value
    return bool(post_message_w(ctypes.c_void_p(int(hwnd)), int(msg), wp, lp))


def _default_terminate_pid(pid: int) -> bool:
    process_terminate = 0x0001
    h = ctypes.windll.kernel32.OpenProcess(process_terminate, False, int(pid))
    if not h:
        return False
    try:
        return bool(ctypes.windll.kernel32.TerminateProcess(h, 0))
    finally:
        ctypes.windll.kernel32.CloseHandle(h)


class CloudBackend:
    """Zero-focus-hijack backend controlling the built-in `azp-cloud.exe` WebView2 shell."""

    is_cloud: bool = True

    def __init__(
        self,
        config: Optional[CloudConfig] = None,
        *,
        _post_message_fn: Optional[Callable[[int, int, int, int], bool]] = None,
        _find_window_fn: Optional[Callable[[], GameWindow]] = None,
        _capture_fn: Optional[Callable[[GameWindow], Image.Image]] = None,
        _terminate_pid_fn: Optional[Callable[[int], bool]] = None,
        _sleep_fn: Optional[Callable[[float], None]] = None,
    ) -> None:
        self.config = config or CloudConfig.from_env()
        self._post_message_fn = _post_message_fn or _default_post_message
        self._find_window_fn = _find_window_fn
        self._capture_fn = _capture_fn
        self._terminate_pid_fn = _terminate_pid_fn or _default_terminate_pid
        self._sleep_fn = _sleep_fn or time.sleep

        self._held_buttons: int = 0
        self._last_cursor_client: Optional[Tuple[int, int]] = None
        self._last_proc: Optional[subprocess.Popen] = None

    def _sleep(self, sec: float) -> None:
        if sec > 0:
            self._sleep_fn(sec)

    # ---- Window Discovery & Lifecycle ----

    def find_window(self, auto_launch: Optional[bool] = None, wait_timeout: float = 30.0) -> GameWindow:
        """Locate the running `Azp.CloudShell` window (optionally auto-launching if missing)."""
        should_launch = self.config.auto_launch if auto_launch is None else bool(auto_launch)
        try:
            if self._find_window_fn is not None:
                return self._find_window_fn()
            return find_game_window(
                title_substr=self.config.title,
                class_name=self.config.window_class,
                use_active_backend=False,
            )
        except RuntimeError:
            if not should_launch:
                raise
            return self.launch(wait_timeout=wait_timeout, reuse_existing=False)

    def set_hide_floating_ball(self, hide: bool = True, gw: Optional[GameWindow] = None) -> bool:
        """Hot-toggle floating ball & latency badge auto-hide on a running CloudShell via ``WM_APP + 1``."""
        gw = gw or self.find_window(auto_launch=False)
        return self._post(gw.hwnd, WM_APP_SET_HIDE_FLOATING_BALL, 1 if hide else 0, 0)

    def launch(self, wait_timeout: float = 30.0, reuse_existing: bool = True) -> GameWindow:
        """Spawn `azp-cloud.exe` detached and wait until its `Azp.CloudShell` window appears.

        When `reuse_existing=True` and a shell window is already running, hot-syncs the
        `hide_floating_ball` toggle via `WM_APP + 1` without restarting the cloud session.
        """
        if reuse_existing:
            try:
                gw = self.find_window(auto_launch=False)
            except RuntimeError:
                gw = None
            if gw is not None:
                self.set_hide_floating_ball(self.config.hide_floating_ball, gw=gw)
                return gw

        exe = self.config.resolve_exe()
        if not exe:
            searched = ", ".join(os.path.join(self.config.repo_root, rel) for rel in EXE_CANDIDATE_RELPATHS)
            raise FileNotFoundError(
                f"azp-cloud.exe not found (searched: {searched}). "
                "Build it with `python azp.py cloud build` or pass --cloud-exe / AZP_CLOUD_EXE."
            )

        os.makedirs(os.path.abspath(str(self.config.user_data_dir)), exist_ok=True)
        os.makedirs(os.path.dirname(os.path.abspath(str(self.config.log_file))), exist_ok=True)

        cmd = self.config.build_cli_args(exe_path=exe)
        flags_breakaway = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB
        flags_fallback = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=self.config.repo_root,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags_breakaway,
                close_fds=True,
            )
        except (PermissionError, OSError):
            proc = subprocess.Popen(
                cmd,
                cwd=self.config.repo_root,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags_fallback,
                close_fds=True,
            )
        self._last_proc = proc

        deadline = time.monotonic() + max(1.0, float(wait_timeout))
        while time.monotonic() < deadline:
            rc = proc.poll()
            if rc is not None:
                raise RuntimeError(
                    f"azp-cloud.exe exited early with code {rc}. Check log: {self.config.log_file}"
                )
            try:
                gw = self.find_window(auto_launch=False)
                if gw.width >= 100 and gw.height >= 100:
                    return gw
            except RuntimeError:
                pass
            self._sleep(0.25)

        raise TimeoutError(
            f"Timed out after {wait_timeout:.1f}s waiting for CloudShell window "
            f"(class={self.config.window_class!r}, title={self.config.title!r})."
        )

    def close(self, timeout: float = 5.0) -> Dict[str, object]:
        """Gracefully close CloudShell via `WM_CLOSE`, terminating only if it does not exit in time.

        Preserves `cache/cloud-shell/WebView2` cookies/session data.
        """
        try:
            gw = self.find_window(auto_launch=False)
        except RuntimeError:
            return {"ok": True, "was_running": False, "closed_gracefully": True}

        self._post(gw.hwnd, WM_CLOSE, 0, 0)
        deadline = time.monotonic() + max(0.2, float(timeout))
        while time.monotonic() < deadline:
            try:
                cur = self.find_window(auto_launch=False)
                if cur.hwnd != gw.hwnd:
                    return {"ok": True, "was_running": True, "hwnd": gw.hwnd, "pid": gw.pid, "closed_gracefully": True}
            except RuntimeError:
                return {"ok": True, "was_running": True, "hwnd": gw.hwnd, "pid": gw.pid, "closed_gracefully": True}
            self._sleep(0.15)

        terminated = self._terminate_pid_fn(gw.pid)
        return {
            "ok": bool(terminated),
            "was_running": True,
            "hwnd": gw.hwnd,
            "pid": gw.pid,
            "closed_gracefully": False,
            "terminated": bool(terminated),
        }

    # ---- Coordinate Scaling ----

    def scale_coords(
        self,
        x: float,
        y: float,
        gw: Optional[GameWindow] = None,
        *,
        normalized: bool = False,
        logical_size: Tuple[int, int] = (LOGICAL_WIDTH, LOGICAL_HEIGHT),
    ) -> Tuple[int, int]:
        """Map canonical 1920x1080 logical (or normalized 0..1) coords to physical CloudShell client px."""
        gw = gw or self.find_window()
        w = max(1, gw.width)
        h = max(1, gw.height)
        if normalized:
            cx = int(round(float(x) * w))
            cy = int(round(float(y) * h))
        else:
            lw, lh = logical_size
            cx = int(round(float(x) * w / float(lw)))
            cy = int(round(float(y) * h / float(lh)))
        cx = max(0, min(w - 1, cx))
        cy = max(0, min(h - 1, cy))
        return cx, cy

    def _resolve_client_xy(
        self,
        x: Optional[float],
        y: Optional[float],
        gw: GameWindow,
        normalized: bool = False,
    ) -> Tuple[int, int]:
        if x is not None and y is not None:
            cx, cy = self.scale_coords(x, y, gw=gw, normalized=normalized)
            self._last_cursor_client = (cx, cy)
            return cx, cy
        if self._last_cursor_client is not None:
            cx, cy = self._last_cursor_client
            return max(0, min(max(0, gw.width - 1), cx)), max(0, min(max(0, gw.height - 1), cy))
        return gw.width // 2, gw.height // 2

    def _client_to_screen(self, gw: GameWindow, cx: int, cy: int) -> Tuple[int, int]:
        return gw.client_rect[0] + int(cx), gw.client_rect[1] + int(cy)

    # ---- Background Capture ----

    def capture(
        self,
        roi: Optional[Tuple[int, int, int, int]] = None,
        scale: float = 1.0,
        grid: bool = False,
        grid_step: int = 160,
        save_path: Optional[str] = None,
        gw: Optional[GameWindow] = None,
        logical_roi: bool = False,
    ) -> Image.Image:
        """Capture CloudShell client area in the background via `PrintWindow(PW_RENDERFULLCONTENT)`."""
        gw = gw or self.find_window()
        if self._capture_fn is not None:
            img = self._capture_fn(gw).convert("RGB")
        else:
            img = capture_background(gw=gw, scale=1.0, save_path=None, use_active_backend=False)

        return postprocess_capture(
            img,
            roi=roi,
            scale=scale,
            grid=grid,
            grid_step=grid_step,
            save_path=save_path,
            logical_roi=logical_roi,
            logical_size=(LOGICAL_WIDTH, LOGICAL_HEIGHT),
        )

    def screencap(
        self,
        roi: Optional[Tuple[int, int, int, int]] = None,
        scale: float = 1.0,
        grid: bool = False,
        grid_step: int = 160,
        save_path: Optional[str] = None,
        gw: Optional[GameWindow] = None,
    ) -> Image.Image:
        """Alias for `capture()`."""
        return self.capture(roi=roi, scale=scale, grid=grid, grid_step=grid_step, save_path=save_path, gw=gw)

    # ---- Background PostMessageW Input ----

    def _post(self, hwnd: int, msg: int, wparam: int, lparam: int) -> bool:
        return bool(self._post_message_fn(int(hwnd), int(msg), int(wparam), int(lparam)))

    def move_to(
        self,
        x: float,
        y: float,
        *,
        normalized: bool = False,
        gw: Optional[GameWindow] = None,
    ) -> bool:
        """Move virtual pointer to scaled client coordinates without stealing desktop cursor.

        Per CloudShell `InputBridge` contract, `WM_MOUSEMOVE` with `wParam == 0` is ignored to
        filter stray physical cursor events; `InputBridge` tracks pressed buttons internally
        from `WM_*BUTTONDOWN/UP`, so passing `MK_LBUTTON` when no button is held dispatches
        CDP `mouseMoved` with `button="none", buttons=0`.
        """
        gw = gw or self.find_window()
        cx, cy = self.scale_coords(x, y, gw=gw, normalized=normalized)
        self._last_cursor_client = (cx, cy)
        wparam = self._held_buttons if self._held_buttons else MK_LBUTTON
        return self._post(gw.hwnd, WM_MOUSEMOVE, wparam, make_lparam(cx, cy))

    def mouse_button(
        self,
        button: str = "left",
        down: bool = True,
        x: Optional[float] = None,
        y: Optional[float] = None,
        *,
        normalized: bool = False,
        gw: Optional[GameWindow] = None,
    ) -> bool:
        """Press or release a mouse button at scaled client coordinates."""
        gw = gw or self.find_window()
        cx, cy = self._resolve_client_xy(x, y, gw=gw, normalized=normalized)
        b = button.lower().strip()

        if b not in MOUSE_BUTTON_SPECS:
            raise ValueError(f"Unsupported mouse button: {button!r}")

        msg_down, msg_up, mk_flag, xbtn_hi = MOUSE_BUTTON_SPECS[b]
        if down:
            self._held_buttons |= mk_flag
            msg = msg_down
        else:
            self._held_buttons &= ~mk_flag
            msg = msg_up

        wparam = self._held_buttons | (xbtn_hi << 16)
        return self._post(gw.hwnd, msg, wparam, make_lparam(cx, cy))

    def click(
        self,
        x: Optional[float] = None,
        y: Optional[float] = None,
        *,
        button: str = "left",
        clicks: int = 1,
        hold: float = 0.05,
        interval: float = 0.08,
        hold_alt: bool = False,
        normalized: bool = False,
        gw: Optional[GameWindow] = None,
    ) -> bool:
        """Click at logical 1920x1080 (or normalized) client coordinates in the background."""
        gw = gw or self.find_window()
        ok = True
        if hold_alt:
            ok = self.key_down("alt", gw=gw) and ok
            self._sleep(0.06)
        try:
            for i in range(max(1, int(clicks))):
                d_ok = self.mouse_button(button, True, x=x, y=y, normalized=normalized, gw=gw)
                try:
                    self._sleep(max(0.015, float(hold)))
                finally:
                    u_ok = self.mouse_button(button, False, x=x, y=y, normalized=normalized, gw=gw)
                ok = ok and d_ok and u_ok
                if i + 1 < clicks:
                    self._sleep(max(0.02, float(interval)))
        finally:
            if hold_alt:
                self._sleep(0.04)
                self.key_up("alt", gw=gw)
        return ok

    def tap(
        self,
        x: float,
        y: float,
        hold: float = 0.05,
        repeat: int = 1,
        interval: float = 0.08,
        normalized: bool = False,
        gw: Optional[GameWindow] = None,
    ) -> bool:
        """Tap helper aliasing left-button `click()`."""
        return self.click(x, y, button="left", clicks=repeat, hold=hold, interval=interval, normalized=normalized, gw=gw)

    def drag(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        duration: float = 0.35,
        steps: int = 18,
        button: str = "left",
        normalized: bool = False,
        gw: Optional[GameWindow] = None,
    ) -> bool:
        """Smooth background drag between logical 1920x1080 (or normalized) coordinates."""
        gw = gw or self.find_window()
        cx1, cy1 = self.scale_coords(x1, y1, gw=gw, normalized=normalized)
        cx2, cy2 = self.scale_coords(x2, y2, gw=gw, normalized=normalized)
        n_steps = max(1, int(steps))
        step_dt = max(0.005, float(duration) / n_steps)

        ok = self.mouse_button(button, True, x=x1, y=y1, normalized=normalized, gw=gw)
        self._sleep(0.035)
        try:
            for i in range(1, n_steps + 1):
                t = i / n_steps
                cx = int(round(cx1 + (cx2 - cx1) * t))
                cy = int(round(cy1 + (cy2 - cy1) * t))
                self._last_cursor_client = (cx, cy)
                # Held button flag in wParam ensures InputBridge forwards the drag move
                ok = self._post(gw.hwnd, WM_MOUSEMOVE, self._held_buttons, make_lparam(cx, cy)) and ok
                self._sleep(step_dt)
        finally:
            self._sleep(0.03)
            ok = self.mouse_button(button, False, x=x2, y=y2, normalized=normalized, gw=gw) and ok
        return ok

    def swipe(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        duration: float = 0.35,
        steps: int = 18,
        gw: Optional[GameWindow] = None,
    ) -> bool:
        """Alias for `drag()`."""
        return self.drag(x1, y1, x2, y2, duration=duration, steps=steps, gw=gw)

    def scroll(
        self,
        delta: int,
        x: Optional[float] = None,
        y: Optional[float] = None,
        *,
        horizontal: bool = False,
        normalized: bool = False,
        gw: Optional[GameWindow] = None,
    ) -> bool:
        """Send mouse wheel notches (+up/zoom-in, -down/zoom-out) using screen coords in `lParam`."""
        gw = gw or self.find_window()
        cx, cy = self._resolve_client_xy(x, y, gw=gw, normalized=normalized)
        # Update hover position first so browser/WebView scroll views target (x, y) reliably
        if x is not None and y is not None:
            self.move_to(x, y, normalized=normalized, gw=gw)
            self._sleep(0.02)
        sx, sy = self._client_to_screen(gw, cx, cy)
        msg = WM_MOUSEHWHEEL if horizontal else WM_MOUSEWHEEL
        wparam = make_wheel_wparam(int(delta) * WHEEL_DELTA, self._held_buttons)
        return self._post(gw.hwnd, msg, wparam, make_lparam(sx, sy))

    def mouse_move_rel(
        self,
        dx: int,
        dy: int = 0,
        *,
        steps: Optional[int] = None,
        step_delay: Optional[float] = None,
        gw: Optional[GameWindow] = None,
    ) -> bool:
        """Send relative 3D camera movement via CloudShell's `MK_XBUTTON2` protocol.

        Encodes each clamped step `(sx, sy)` (`|sx|, |sy| <= 120`) as:
        `PostMessageW(hwnd, WM_MOUSEMOVE, MK_XBUTTON2, MAKELPARAM(center_x + sx, center_y + sy))`.
        """
        gw = gw or self.find_window()
        scaled_dx = int(round(dx * self.config.camera_scale))
        scaled_dy = int(round(dy * self.config.camera_scale))
        chunks = batch_relative_deltas(
            scaled_dx,
            scaled_dy,
            max_step=self.config.max_rel_step,
            steps=steps,
        )
        if not chunks:
            return True

        mid_x = gw.width // 2
        mid_y = gw.height // 2
        delay = self.config.rel_step_delay if step_delay is None else float(step_delay)
        ok = True
        for idx, (sx, sy) in enumerate(chunks):
            lp = make_lparam(mid_x + sx, mid_y + sy)
            ok = self._post(gw.hwnd, WM_MOUSEMOVE, MK_XBUTTON2, lp) and ok
            if delay > 0 and idx + 1 < len(chunks):
                self._sleep(delay)
        return ok

    def turn_camera(
        self,
        dx: int,
        dy: int = 0,
        steps: Optional[int] = 12,
        step_delay: Optional[float] = None,
        gw: Optional[GameWindow] = None,
    ) -> bool:
        """Rotate 3D camera via relative `MK_XBUTTON2` deltas."""
        return self.mouse_move_rel(dx, dy, steps=steps, step_delay=step_delay, gw=gw)

    def key_down(self, key: Union[str, int], gw: Optional[GameWindow] = None) -> bool:
        """Send background `WM_KEYDOWN` with extended key bit 24 when required."""
        gw = gw or self.find_window()
        vk, extended = resolve_vk(key)
        return self._post(gw.hwnd, WM_KEYDOWN, vk, make_key_lparam(extended=extended, key_up=False))

    def key_up(self, key: Union[str, int], gw: Optional[GameWindow] = None) -> bool:
        """Send background `WM_KEYUP` with extended key bit 24 when required."""
        gw = gw or self.find_window()
        vk, extended = resolve_vk(key)
        return self._post(gw.hwnd, WM_KEYUP, vk, make_key_lparam(extended=extended, key_up=True))

    def key_press(
        self,
        key: Union[str, int],
        hold: float = 0.06,
        repeat: int = 1,
        interval: float = 0.10,
        after: float = 0.04,
        gw: Optional[GameWindow] = None,
    ) -> bool:
        """Tap a key via background `WM_KEYDOWN` / `WM_KEYUP`."""
        gw = gw or self.find_window()
        ok = True
        for i in range(max(1, int(repeat))):
            d_ok = self.key_down(key, gw=gw)
            try:
                self._sleep(max(0.015, float(hold)))
            finally:
                u_ok = self.key_up(key, gw=gw)
            ok = ok and d_ok and u_ok
            if i + 1 < repeat:
                self._sleep(max(0.02, float(interval)))
            elif after > 0:
                self._sleep(float(after))
        return ok

    def press_key(
        self,
        key: Union[str, int],
        hold: float = 0.06,
        repeat: int = 1,
        interval: float = 0.10,
        gw: Optional[GameWindow] = None,
    ) -> bool:
        """Alias for `key_press()`."""
        return self.key_press(key, hold=hold, repeat=repeat, interval=interval, after=0.0, gw=gw)

    def hold_keys(self, keys: Iterable[Union[str, int]], duration: float, gw: Optional[GameWindow] = None) -> bool:
        """Hold multiple keys simultaneously via background `WM_KEYDOWN` and release cleanly."""
        gw = gw or self.find_window()
        keys_list = list(keys)
        ok = True
        try:
            for k in keys_list:
                ok = self.key_down(k, gw=gw) and ok
            self._sleep(max(0.0, float(duration)))
        finally:
            for k in reversed(keys_list):
                ok = self.key_up(k, gw=gw) and ok
        return ok

    def release_movement_keys(self, gw: Optional[GameWindow] = None) -> None:
        """Release all common movement/modifier keys cleanly."""
        gw = gw or self.find_window()
        for k in ("w", "a", "s", "d", "shift", "alt", "space", "ctrl"):
            self.key_up(k, gw=gw)

    def type_text(self, text: str, char_delay: float = 0.005, gw: Optional[GameWindow] = None) -> bool:
        """Send text via `WM_CHAR` with UTF-16 code units (including surrogate pairs) and `lParam=0`."""
        gw = gw or self.find_window()
        units = encode_utf16_units(text)
        ok = True
        for idx, unit in enumerate(units):
            ok = self._post(gw.hwnd, WM_CHAR, unit, 0) and ok
            if char_delay > 0 and idx + 1 < len(units):
                self._sleep(char_delay)
        return ok

    def input_text(self, text: str, gw: Optional[GameWindow] = None) -> bool:
        """Alias for `type_text()`."""
        return self.type_text(text, gw=gw)

    def info(self) -> Dict[str, object]:
        """Return diagnostic metadata about the CloudShell executable and running window."""
        exe = self.config.resolve_exe()
        out: Dict[str, object] = {
            "backend": "cloud",
            "exe": exe,
            "exe_exists": bool(exe and os.path.isfile(exe)),
            "url": self.config.url,
            "window_class": self.config.window_class,
            "title": self.config.title,
            "configured_size": [self.config.width, self.config.height],
            "user_data_dir": os.path.abspath(str(self.config.user_data_dir)),
            "log_file": os.path.abspath(str(self.config.log_file)),
            "hide_floating_ball": self.config.hide_floating_ball,
            "running": False,
        }
        try:
            gw = self.find_window(auto_launch=False)
            t0 = time.perf_counter()
            img = self.capture(gw=gw)
            cap_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            out.update(
                {
                    "running": True,
                    "hwnd": gw.hwnd,
                    "pid": gw.pid,
                    "window_title": gw.title,
                    "client_rect": list(gw.client_rect),
                    "size": [gw.width, gw.height],
                    "capture_size": list(img.size),
                    "capture_ms": cap_ms,
                }
            )
        except RuntimeError:
            pass
        return out


__all__ = [
    "CREATE_BREAKAWAY_FROM_JOB",
    "CREATE_NEW_PROCESS_GROUP",
    "CloudBackend",
    "CloudConfig",
    "DEFAULT_CAMERA_PX_PER_DEG",
    "DEFAULT_HEIGHT",
    "DEFAULT_MAX_REL_STEP",
    "DEFAULT_REL_STEP_DELAY",
    "DEFAULT_TITLE",
    "DEFAULT_URL",
    "DEFAULT_URL_PRESET",
    "DEFAULT_WIDTH",
    "DETACHED_PROCESS",
    "EXE_CANDIDATE_RELPATHS",
    "EXTENDED_VKS",
    "KEY_NAME_TO_VK",
    "KF_EXTENDED_LPARAM_BIT",
    "KF_KEYUP_LPARAM_BITS",
    "LOGICAL_HEIGHT",
    "LOGICAL_WIDTH",
    "MK_CONTROL",
    "MK_LBUTTON",
    "MK_MBUTTON",
    "MK_RBUTTON",
    "MK_SHIFT",
    "MK_XBUTTON1",
    "MK_XBUTTON2",
    "MOUSE_BUTTON_SPECS",
    "ROOT_DIR",
    "URL_PRESETS",
    "WHEEL_DELTA",
    "WINDOW_CLASS",
    "WM_APP",
    "WM_APP_SET_HIDE_FLOATING_BALL",
    "WM_CHAR",
    "WM_CLOSE",
    "WM_KEYDOWN",
    "WM_KEYUP",
    "WM_LBUTTONDOWN",
    "WM_LBUTTONUP",
    "WM_MBUTTONDOWN",
    "WM_MBUTTONUP",
    "WM_MOUSEHWHEEL",
    "WM_MOUSEMOVE",
    "WM_MOUSEWHEEL",
    "WM_RBUTTONDOWN",
    "WM_RBUTTONUP",
    "WM_XBUTTONDOWN",
    "WM_XBUTTONUP",
    "XBUTTON1",
    "XBUTTON2",
    "batch_relative_deltas",
    "encode_utf16_units",
    "find_cloud_exe",
    "get_active_cloud_backend",
    "get_cloud_backend",
    "make_key_lparam",
    "make_lparam",
    "make_wheel_wparam",
    "normalize_backend_name",
    "resolve_url",
    "resolve_vk",
    "set_active_cloud_backend",
    "set_cloud_backend",
    "unpack_lparam",
    "use_cloud_backend",
]
