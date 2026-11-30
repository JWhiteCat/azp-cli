"""Pure Win32 PostMessageW input protocol constants and packing helpers for CloudShell.

Zero Win32 runtime side effects: safe to import offline or on non-Windows platforms.
Matches the `CloudShell/src/KeyMap.cpp` and `CloudShell/src/InputBridge.cpp` contract.
"""
from __future__ import annotations

import math
import struct
from typing import Dict, List, Optional, Tuple, Union

# Win32 window messages
WM_CLOSE = 0x0010
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN = 0x020B
WM_XBUTTONUP = 0x020C
WM_MOUSEHWHEEL = 0x020E
WM_APP = 0x8000
# Matches CloudShell ShellWindow::kMsgSetHideFloatingBall (WM_APP + 1; wParam != 0 enables)
WM_APP_SET_HIDE_FLOATING_BALL = WM_APP + 1

# Mouse key state flags (wParam)
MK_LBUTTON = 0x0001
MK_RBUTTON = 0x0002
MK_SHIFT = 0x0004
MK_CONTROL = 0x0008
MK_MBUTTON = 0x0010
MK_XBUTTON1 = 0x0020
MK_XBUTTON2 = 0x0040

XBUTTON1 = 0x0001
XBUTTON2 = 0x0002

WHEEL_DELTA = 120

# Relative mouse delta clamping default for MK_XBUTTON2 camera steering
DEFAULT_MAX_REL_STEP = 120

# Extended key bit in Win32 WM_KEYDOWN / WM_KEYUP lParam (bit 24)
KF_EXTENDED_LPARAM_BIT = 1 << 24
KF_KEYUP_LPARAM_BITS = (1 << 30) | (1 << 31)

# Canonical mouse button -> (down_msg, up_msg, mk_flag, xbutton_hiword)
MOUSE_BUTTON_SPECS: Dict[str, Tuple[int, int, int, int]] = {
    "left": (WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON, 0),
    "right": (WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON, 0),
    "middle": (WM_MBUTTONDOWN, WM_MBUTTONUP, MK_MBUTTON, 0),
    "x1": (WM_XBUTTONDOWN, WM_XBUTTONUP, MK_XBUTTON1, XBUTTON1),
    "back": (WM_XBUTTONDOWN, WM_XBUTTONUP, MK_XBUTTON1, XBUTTON1),
    "x2": (WM_XBUTTONDOWN, WM_XBUTTONUP, MK_XBUTTON2, XBUTTON2),
    "forward": (WM_XBUTTONDOWN, WM_XBUTTONUP, MK_XBUTTON2, XBUTTON2),
}

# Canonical key name -> (Win32 VK code, is_extended)
# Matches CloudShell/src/KeyMap.cpp and InputBridge.cpp contract.
KEY_NAME_TO_VK: Dict[str, Tuple[int, bool]] = {
    # Letters A-Z
    **{chr(ord("a") + i): (0x41 + i, False) for i in range(26)},
    # Top-row digits 0-9
    **{str(i): (0x30 + i, False) for i in range(10)},
    # Function keys F1-F24
    **{f"f{i}": (0x6F + i, False) for i in range(1, 25)},
    # Numpad digits
    **{f"num{i}": (0x60 + i, False) for i in range(10)},
    **{f"numpad{i}": (0x60 + i, False) for i in range(10)},
    # Control & navigation keys
    "esc": (0x1B, False),
    "escape": (0x1B, False),
    "enter": (0x0D, False),
    "return": (0x0D, False),
    "numpadenter": (0x0D, True),
    "tab": (0x09, False),
    "space": (0x20, False),
    "backspace": (0x08, False),
    "back": (0x08, False),
    "caps": (0x14, False),
    "capslock": (0x14, False),
    # Extended navigation keys (bit 24 set)
    "up": (0x26, True),
    "down": (0x28, True),
    "left": (0x25, True),
    "right": (0x27, True),
    "insert": (0x2D, True),
    "ins": (0x2D, True),
    "delete": (0x2E, True),
    "del": (0x2E, True),
    "home": (0x24, True),
    "end": (0x23, True),
    "pageup": (0x21, True),
    "pgup": (0x21, True),
    "pagedown": (0x22, True),
    "pgdn": (0x22, True),
    # Modifiers
    "shift": (0xA0, False),
    "lshift": (0xA0, False),
    "rshift": (0xA1, False),
    "ctrl": (0xA2, False),
    "lctrl": (0xA2, False),
    "rctrl": (0xA3, True),
    "alt": (0xA4, False),
    "lalt": (0xA4, False),
    "ralt": (0xA5, True),
    "win": (0x5B, True),
    "lwin": (0x5B, True),
    "meta": (0x5B, True),
    "rwin": (0x5C, True),
    # Numpad operators
    "multiply": (0x6A, False),
    "add": (0x6B, False),
    "subtract": (0x6D, False),
    "decimal": (0x6E, False),
    "divide": (0x6F, True),
    # US OEM punctuation
    ";": (0xBA, False),
    "semicolon": (0xBA, False),
    "=": (0xBB, False),
    "equal": (0xBB, False),
    ",": (0xBC, False),
    "comma": (0xBC, False),
    "-": (0xBD, False),
    "minus": (0xBD, False),
    ".": (0xBE, False),
    "period": (0xBE, False),
    "/": (0xBF, False),
    "slash": (0xBF, False),
    "`": (0xC0, False),
    "backquote": (0xC0, False),
    "[": (0xDB, False),
    "bracketleft": (0xDB, False),
    "\\": (0xDC, False),
    "backslash": (0xDC, False),
    "]": (0xDD, False),
    "bracketright": (0xDD, False),
    "'": (0xDE, False),
    "quote": (0xDE, False),
}

# Set of VKs that should default to extended=True if supplied as raw integer
EXTENDED_VKS = frozenset({0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0xA3, 0xA5})


def make_lparam(x: int, y: int) -> int:
    """Pack signed 16-bit (x, y) into a Win32 LPARAM (`MAKELPARAM`)."""
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def unpack_lparam(lparam: int) -> Tuple[int, int]:
    """Unpack Win32 LPARAM into signed 16-bit (x, y) coordinates."""
    x = lparam & 0xFFFF
    y = (lparam >> 16) & 0xFFFF
    if x >= 0x8000:
        x -= 0x10000
    if y >= 0x8000:
        y -= 0x10000
    return x, y


def make_wheel_wparam(delta: int, buttons: int = 0) -> int:
    """Pack wheel delta (high 16-bit signed) and button state (low 16-bit) into WPARAM."""
    return ((int(delta) & 0xFFFF) << 16) | (int(buttons) & 0xFFFF)


def make_key_lparam(extended: bool = False, key_up: bool = False, repeat_count: int = 1) -> int:
    """Construct Win32 WM_KEYDOWN / WM_KEYUP lParam with bit 24 set for extended keys."""
    lp = max(1, int(repeat_count)) & 0xFFFF
    if extended:
        lp |= KF_EXTENDED_LPARAM_BIT
    if key_up:
        lp |= KF_KEYUP_LPARAM_BITS
    return lp


def resolve_vk(key: Union[str, int]) -> Tuple[int, bool]:
    """Resolve key name or raw VK int to `(vk_code, is_extended)`."""
    if isinstance(key, int):
        vk = int(key)
        if not (0 <= vk <= 0xFF):
            raise ValueError(f"VK code out of range: {vk}")
        return vk, (vk in EXTENDED_VKS)
    k = str(key).strip().lower()
    if k in KEY_NAME_TO_VK:
        return KEY_NAME_TO_VK[k]
    raise ValueError(f"Unsupported key for CloudShell: {key!r}")


def encode_utf16_units(text: str) -> List[int]:
    """Encode a Python string into UTF-16 code units (including surrogate pairs) for `WM_CHAR` / `KEYEVENTF_UNICODE`."""
    if not text:
        return []
    raw = text.encode("utf-16-le")
    count = len(raw) // 2
    return list(struct.unpack(f"<{count}H", raw))


def batch_relative_deltas(
    dx: int,
    dy: int = 0,
    max_step: int = DEFAULT_MAX_REL_STEP,
    steps: Optional[int] = None,
) -> List[Tuple[int, int]]:
    """Split `(dx, dy)` into integer micro-steps with `|sx|, |sy| <= max_step` and exact sum."""
    dx_i = int(round(dx))
    dy_i = int(round(dy))
    if dx_i == 0 and dy_i == 0:
        return []
    cap = max(1, int(max_step))
    min_steps = max(1, math.ceil(abs(dx_i) / cap), math.ceil(abs(dy_i) / cap))
    n_steps = max(min_steps, int(steps) if steps is not None else min_steps)

    out: List[Tuple[int, int]] = []
    sent_x = 0
    sent_y = 0
    for i in range(1, n_steps + 1):
        target_x = int(round(dx_i * i / n_steps))
        target_y = int(round(dy_i * i / n_steps))
        sx = target_x - sent_x
        sy = target_y - sent_y
        # Guarantee strict clamp even under rounding edge cases
        sx = max(-cap, min(cap, sx))
        sy = max(-cap, min(cap, sy))
        if sx != 0 or sy != 0:
            out.append((sx, sy))
            sent_x += sx
            sent_y += sy

    # Flush any residual (should be 0, safeguarded for extreme rounding cases)
    rem_x = dx_i - sent_x
    rem_y = dy_i - sent_y
    while rem_x != 0 or rem_y != 0:
        sx = max(-cap, min(cap, rem_x))
        sy = max(-cap, min(cap, rem_y))
        out.append((sx, sy))
        rem_x -= sx
        rem_y -= sy
    return out


__all__ = [
    "DEFAULT_MAX_REL_STEP",
    "EXTENDED_VKS",
    "KEY_NAME_TO_VK",
    "KF_EXTENDED_LPARAM_BIT",
    "KF_KEYUP_LPARAM_BITS",
    "MK_CONTROL",
    "MK_LBUTTON",
    "MK_MBUTTON",
    "MK_RBUTTON",
    "MK_SHIFT",
    "MK_XBUTTON1",
    "MK_XBUTTON2",
    "MOUSE_BUTTON_SPECS",
    "WHEEL_DELTA",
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
    "make_key_lparam",
    "make_lparam",
    "make_wheel_wparam",
    "resolve_vk",
    "unpack_lparam",
]
