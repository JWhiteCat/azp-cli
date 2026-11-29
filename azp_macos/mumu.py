"""macOS MuMu control through its documented Android Debug Bridge interface.

MuMu's Windows capture and multitouch DLLs have no macOS equivalent. This
backend exposes Android screenshot, tap, swipe, text, and keyevent operations.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

from .coords import CanvasGeometry

DEFAULT_PACKAGE = "com.manjuu.promilia"
JOYSTICK_CENTER = (298, 795)
JOYSTICK_RADIUS = 135
CAMERA_ANCHOR = (1180, 480)
MOBILE_MINIMAP_CENTER = (200, 175)
ADB_PATHS = (
    "/Applications/MuMuPlayer.app/Contents/MacOS/MuMuPlayerPro.app/Contents/MacOS/tools/adb",
    "/Applications/MuMuPlayer.app/Contents/MacOS/MuMuEmulator.app/Contents/MacOS/tools/adb",
)
KEY_CODES = {
    "home": 3, "back": 4, "esc": 4, "escape": 4,
    "up": 19, "down": 20, "left": 21, "right": 22,
    "enter": 66, "return": 66, "space": 62, "tab": 61,
    "backspace": 67, "delete": 112, "menu": 82,
    "shift": 59, "lshift": 59, "rshift": 60,
    "ctrl": 113, "lctrl": 113, "rctrl": 114,
    "alt": 57, "lalt": 57, "ralt": 58,
}


def discover_adb(explicit: Optional[str] = None) -> str:
    configured = explicit or os.environ.get("AZP_MUMU_ADB")
    if configured:
        path = Path(configured).expanduser()
        resolved = str(path.resolve()) if path.is_file() else shutil.which(configured)
        if not resolved:
            raise RuntimeError(f"The configured ADB executable was not found: {configured}")
        return resolved
    candidates = [*ADB_PATHS, shutil.which("adb")]
    for candidate in candidates:
        if candidate and Path(candidate).expanduser().is_file():
            return str(Path(candidate).expanduser().resolve())
    raise RuntimeError(
        "ADB was not found. Install Android platform-tools or supply --mumu-adb PATH. "
        "MuMu for Mac exposes the device port under Developer > Open ADB."
    )


def resolve_android_key(key: str) -> int:
    value = key.strip().lower()
    if value in KEY_CODES:
        return KEY_CODES[value]
    if len(value) == 1 and "a" <= value <= "z":
        return 29 + ord(value) - ord("a")
    if len(value) == 1 and value.isdigit():
        return 7 + int(value)
    if value.isdigit():
        return int(value)
    raise ValueError(f"Unknown Android key {key!r}. Use an Android KEYCODE number or a navigation key.")


@dataclass
class MumuConfig:
    adb: Optional[str] = None
    address: Optional[str] = None
    package: str = DEFAULT_PACKAGE

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_.]+", self.package):
            raise ValueError("The Android package must contain only letters, digits, dots, and underscores.")


class MumuBackend:
    def __init__(self, config: Optional[MumuConfig] = None) -> None:
        self.config = config or MumuConfig(
            adb=os.environ.get("AZP_MUMU_ADB"),
            address=os.environ.get("AZP_MUMU_ADDRESS"),
            package=os.environ.get("AZP_MUMU_PACKAGE", DEFAULT_PACKAGE),
        )
        self.adb = discover_adb(self.config.adb)
        self._serial: Optional[str] = None
        self._geometry: Optional[CanvasGeometry] = None

    def _run(self, arguments: List[str], binary: bool = False, timeout: float = 20.0) -> Any:
        result = subprocess.run(
            [self.adb, *arguments], capture_output=True, text=not binary, timeout=timeout, check=False
        )
        if result.returncode:
            error = result.stderr.decode("utf-8", errors="replace") if binary else result.stderr
            raise RuntimeError(f"ADB failed ({result.returncode}): {error.strip()}")
        return result.stdout

    def list_instances(self) -> List[Dict[str, str]]:
        devices = []
        for line in self._run(["devices", "-l"]).splitlines()[1:]:
            fields = line.split()
            if len(fields) >= 2:
                devices.append({"address": fields[0], "state": fields[1], "details": " ".join(fields[2:])})
        return devices

    def _device(self) -> str:
        if self._serial:
            return self._serial
        devices = self.list_instances()
        address = self.config.address
        if address:
            selected = next((device for device in devices if device["address"] == address), None)
            if selected is None and re.fullmatch(r"(?:127\.0\.0\.1|localhost):\d+", address):
                self._run(["connect", address])
                devices = self.list_instances()
                selected = next((device for device in devices if device["address"] == address), None)
            if selected is None or selected["state"] != "device":
                raise RuntimeError(f"Android device {address!r} is unavailable. Run mumu-list and check MuMu's Open ADB port.")
            self._serial = address
            return address

        # Auto-selection is restricted to local emulators with the requested
        # game installed. USB phones require an explicit address.
        matches = []
        for device in devices:
            serial = device["address"]
            if device["state"] != "device" or not re.fullmatch(r"(?:127\.0\.0\.1|localhost):\d+|emulator-\d+", serial):
                continue
            package = self._run(["-s", serial, "shell", shlex.join(["pm", "path", self.config.package])])
            if package.strip().startswith("package:"):
                matches.append(serial)
        if len(matches) != 1:
            raise RuntimeError(
                "Choose a MuMu device with --mumu-addr ADDRESS. "
                f"Found {len(matches)} local emulators containing {self.config.package}. Run mumu-list to inspect connected devices."
            )
        self._serial = matches[0]
        return self._serial

    def shell(self, arguments: List[str], timeout: float = 20.0) -> str:
        return self._run(["-s", self._device(), "shell", shlex.join(arguments)], timeout=timeout)

    def capture(self) -> Tuple[Image.Image, CanvasGeometry]:
        raw = self._run(["-s", self._device(), "exec-out", "screencap", "-p"], binary=True)
        image = Image.open(BytesIO(raw)).convert("RGB")
        self._geometry = CanvasGeometry(image.width, image.height, 0, 0, image.width, image.height)
        return image, self._geometry

    def geometry(self) -> CanvasGeometry:
        if self._geometry is None:
            self.capture()
        assert self._geometry is not None
        return self._geometry

    def map_point(self, x: float, y: float, anchor: str = "auto", raw: bool = False) -> Tuple[int, int]:
        geometry = self.geometry()
        px, py = (x, y) if raw else geometry.map_point(x, y, anchor=anchor)
        return (
            max(0, min(geometry.width - 1, round(px))),
            max(0, min(geometry.height - 1, round(py))),
        )

    def tap(
        self, x: float, y: float, anchor: str = "auto", raw: bool = False, hold: float = 0.05
    ) -> Tuple[int, int]:
        point = self.map_point(x, y, anchor, raw)
        if hold > 0.15:
            self.shell(["input", "swipe", *map(str, (*point, *point, max(1, round(hold * 1000))))],
                       timeout=max(20.0, hold + 5.0))
        else:
            self.shell(["input", "tap", str(point[0]), str(point[1])])
        return point

    def swipe(
        self, x1: float, y1: float, x2: float, y2: float,
        duration: float = 0.35, anchor: str = "center", raw: bool = False,
    ) -> None:
        start = self.map_point(x1, y1, anchor, raw)
        end = self.map_point(x2, y2, anchor, raw)
        self.shell(["input", "swipe", *map(str, (*start, *end, max(1, round(duration * 1000))))],
                   timeout=max(20.0, duration + 5.0))

    def joystick_walk(
        self, direction: str = "w", duration: float = 2.0,
        sprint: bool = False, jump: bool = False, spam_f: bool = False,
    ) -> Dict[str, Any]:
        """Move with one joystick swipe, using half/full stick radius for walking/running."""
        if jump or spam_f:
            raise ValueError("MuMu ADB movement uses one finger. Concurrent --jump and --spam-f require multitouch.")
        if not math.isfinite(duration) or duration < 0:
            raise ValueError("Movement duration must be finite and nonnegative.")
        direction = direction.strip().lower()
        if not direction or any(key not in "wasd" for key in direction):
            raise ValueError("Use a movement direction containing w, a, s, or d.")
        vx = direction.count("d") - direction.count("a")
        vy = direction.count("s") - direction.count("w")
        distance = math.hypot(vx, vy)
        radius = JOYSTICK_RADIUS if sprint else JOYSTICK_RADIUS * 0.5
        result = {
            "ok": True, "backend": "mumu", "transport": "adb", "dir": direction,
            "sec": duration, "sprint": sprint, "speed_control": "joystick_radius",
            "joystick_radius": radius, "sprint_button": False,
            "jump": False, "spam_f": False, "moved": False,
        }
        if distance == 0 or duration == 0:
            return result
        tx = JOYSTICK_CENTER[0] + vx / distance * radius
        ty = JOYSTICK_CENTER[1] + vy / distance * radius
        self.swipe(*JOYSTICK_CENTER, tx, ty, duration=duration, anchor="bl")
        result["moved"] = True
        return result

    def turn_camera(
        self, dx: float, dy: float = 0.0, duration: float = 0.24,
    ) -> Dict[str, Any]:
        """Swipe the calibrated camera area, splitting large logical deltas at its boundaries."""
        if not all(math.isfinite(value) for value in (dx, dy, duration)) or duration < 0:
            raise ValueError("Camera deltas and duration must be finite, with a nonnegative duration.")
        x1, y1 = CAMERA_ANCHOR
        room_x = (1840 - x1) if dx >= 0 else (x1 - 300)
        room_y = (920 - y1) if dy >= 0 else (y1 - 120)
        swipes = int(math.ceil(max(abs(dx) / room_x, abs(dy) / room_y)))
        for _ in range(swipes):
            self.swipe(x1, y1, x1 + dx / swipes, y1 + dy / swipes,
                       duration=duration / swipes, anchor="center")
        return {
            "ok": True, "backend": "mumu", "transport": "adb", "dx": dx, "dy": dy,
            "swipes": swipes, "duration_sec": duration, "interpolation": "android_swipe",
        }

    def press_key(self, key: str, longpress: bool = False) -> None:
        args = ["input", "keyevent"]
        if longpress:
            args.append("--longpress")
        self.shell([*args, str(resolve_android_key(key))])

    def type_text(self, text: str) -> None:
        if not text.isascii():
            raise ValueError("Android 'input text' supports ASCII here. Enter Chinese text with the device keyboard.")
        self.shell(["input", "text", text.replace(" ", "%s")])

    def status(self) -> Dict[str, Any]:
        serial = self._device()
        return {
            "backend": "mumu", "transport": "adb", "address": serial, "adb": self.adb,
            "package": self.config.package,
            "package_installed": self.shell(["pm", "path", self.config.package]).strip().startswith("package:"),
            "display": self.shell(["wm", "size"]).strip(),
            "capture_enhanced": False, "input_enhanced": False,
            "multi_touch_supported": False, "layout": "mobile",
            "movement_speed_control": "joystick_radius", "concurrent_jump_interact": False,
            "capabilities": ["screenshot", "tap", "swipe", "joystick_movement", "camera_swipe",
                             "dismiss", "android_keyevent", "ascii_text"],
        }


def backend_from_args(args: argparse.Namespace) -> MumuBackend:
    return MumuBackend(MumuConfig(
        adb=getattr(args, "mumu_adb", None) or os.environ.get("AZP_MUMU_ADB"),
        address=getattr(args, "mumu_addr", None) or os.environ.get("AZP_MUMU_ADDRESS"),
        package=getattr(args, "mumu_package", None) or os.environ.get("AZP_MUMU_PACKAGE", DEFAULT_PACKAGE),
    ))


def capture_frame(args: argparse.Namespace) -> Image.Image:
    return backend_from_args(args).capture()[0]


def tap_reference(args: argparse.Namespace, x: float, y: float, clicks: int = 1, hold: float = 0.05) -> None:
    backend = backend_from_args(args)
    for _ in range(max(1, clicks)):
        backend.tap(x, y, anchor="stretch", hold=hold)
        time.sleep(max(0.0, hold))


def detect_mobile_pois(image: Image.Image, geometry: CanvasGeometry) -> Dict[str, Any]:
    """Return provisional mobile minimap candidates using the documented mobile center."""
    from .nav import detect_pois
    from .vision import minimap_bounds

    arr = np.asarray(image.convert("RGB"))
    pc_x, pc_y, radius = minimap_bounds(geometry)
    mobile_x, mobile_y = geometry.map_point(*MOBILE_MINIMAP_CENTER, anchor="tl")
    mobile_x, mobile_y = round(mobile_x), round(mobile_y)
    offset_x, offset_y = mobile_x - pc_x, mobile_y - pc_y
    translated = np.zeros_like(arr)
    height, width = arr.shape[:2]
    if offset_x < width and offset_y < height:
        translated[:height - offset_y, :width - offset_x] = arr[offset_y:, offset_x:]
    detected = detect_pois(translated, geometry)
    heading = detected["heading"]
    if heading["method"] not in ("fov_cone", "arrow_only"):
        heading = None
    candidates = []
    for poi in detected["pois"]:
        # A uniform white ring has its centroid in the player area, with no POI signal.
        if poi["dist_norm"] < 17.0 / 86.0:
            continue
        candidates.append({**poi, "x": poi["x"] + offset_x, "y": poi["y"] + offset_y, "verified": False})
    return {
        "ok": True, "backend": "mumu", "layout": "mobile", "heading": heading, "pois": candidates,
        "geometry_estimated": True, "candidates_verified": False,
        "minimap": {"center": [mobile_x, mobile_y], "radius": radius,
                    "reference_center": list(MOBILE_MINIMAP_CENTER), "reference_radius": 86},
    }


def _print(result: Any) -> None:
    print(json.dumps(result, ensure_ascii=False, indent=2))


def handle_shared_command(args: argparse.Namespace) -> bool:
    """Dispatch the shared low-level commands supported by Android ADB."""
    if args.cmd not in ("status", "snap", "bg-snap", "pois", "key", "click", "drag", "type",
                        "move", "walk", "run", "turn", "dismiss"):
        return False
    backend = backend_from_args(args)
    result: Dict[str, Any]
    if args.cmd == "status":
        result = backend.status()
    elif args.cmd in ("snap", "bg-snap"):
        from .web_win import save_snapshot
        image, geometry = backend.capture()
        scale = 1.0 if args.full or args.roi else args.scale
        path = save_snapshot(
            image, args.out, grid=args.grid, grid_step=args.grid_step,
            roi=tuple(args.roi) if args.roi else None, scale=scale, quality=args.quality,
            ref_size=(geometry.width, geometry.height) if args.grid else None,
        )
        result = {"saved": str(path), "canvas_size": [geometry.width, geometry.height], "transport": "adb"}
    elif args.cmd == "pois":
        image, geometry = backend.capture()
        result = detect_mobile_pois(image, geometry)
    elif args.cmd in ("move", "walk", "run"):
        result = backend.joystick_walk(args.dir, args.sec, args.sprint, args.jump, args.spam_f)
    elif args.cmd == "turn":
        steps = args.steps if args.steps is not None else 14
        if steps < 1 or args.step_ms < 1:
            raise ValueError("Camera --steps and --step-ms must be positive.")
        result = backend.turn_camera(args.dx, args.dy, duration=max(0.08, steps * args.step_ms / 1000.0))
    elif args.cmd == "dismiss":
        interval = getattr(args, "interval", 0.35)
        for _ in range(args.clicks):
            backend.tap(960, 920, anchor="bc")
            time.sleep(max(0.0, interval))
        result = {"ok": True, "backend": "mumu", "transport": "adb", "clicks": args.clicks, "interval": interval}
    elif args.cmd == "key":
        for _ in range(max(1, args.repeat)):
            backend.press_key(args.key, longpress=args.hold >= 0.5)
            time.sleep(max(0.0, args.interval))
        result = {"key": args.key, "repeat": args.repeat, "android_keyevent": True}
    elif args.cmd == "click":
        if args.button != "left" or args.alt:
            raise ValueError("MuMu ADB click supports a touchscreen tap. Use --button left without --alt.")
        point = None
        for _ in range(max(1, getattr(args, "clicks", 1))):
            point = backend.tap(args.x, args.y, args.anchor, args.raw, hold=getattr(args, "hold", 0.05))
        result = {"tap": point, "clicks": getattr(args, "clicks", 1)}
    elif args.cmd == "drag":
        if args.button != "left":
            raise ValueError("MuMu ADB drag supports a single-finger touchscreen swipe with --button left.")
        backend.swipe(args.x1, args.y1, args.x2, args.y2, args.duration, args.anchor, args.raw)
        result = {"swiped": True}
    else:
        delay = getattr(args, "char_delay", 0.0)
        if delay > 0:
            if not args.text.isascii():
                raise ValueError("Android 'input text' supports ASCII here. Enter Chinese text with the device keyboard.")
            for char in args.text:
                backend.type_text(char)
                time.sleep(delay)
        else:
            backend.type_text(args.text)
        result = {"typed": len(args.text), "transport": "adb"}
    _print(result)
    return True


def dispatch(args: argparse.Namespace) -> None:
    backend = backend_from_args(args)
    command = args.cmd.removeprefix("mumu-")
    if command == "list":
        result = {"adb": backend.adb, "devices": backend.list_instances()}
    elif command in ("status", "test"):
        result = backend.status()
        if command == "test":
            start = time.perf_counter()
            frames = max(1, args.frames)
            for _ in range(frames):
                image, _ = backend.capture()
            result.update(capture_ms=round((time.perf_counter() - start) * 1000 / frames, 1), frames=frames, size=list(image.size))
            if args.out:
                from .web_win import save_snapshot
                result["saved"] = str(save_snapshot(image, args.out))
    elif command == "snap":
        from .web_win import save_snapshot
        image, _ = backend.capture()
        path = save_snapshot(
            image, args.out, roi=tuple(args.roi) if args.roi else None,
            scale=args.scale, grid=args.grid, grid_step=args.grid_step,
        )
        result = {"saved": str(path), "size": list(image.size)}
    elif command == "tap":
        if args.contact != 0:
            raise ValueError("MuMu macOS ADB supports one finger with --contact 0.")
        point = None
        for _ in range(max(1, args.repeat)):
            point = backend.tap(args.x, args.y, anchor=args.anchor, raw=args.raw, hold=args.hold)
            time.sleep(max(0.0, args.interval))
        result = {"tap": point, "repeat": args.repeat}
    elif command == "swipe":
        if args.contact != 0:
            raise ValueError("MuMu macOS ADB supports one finger with --contact 0.")
        backend.swipe(args.x1, args.y1, args.x2, args.y2, args.duration, anchor=args.anchor, raw=args.raw)
        result = {"swiped": True}
    elif command == "key":
        for _ in range(max(1, args.repeat)):
            backend.press_key(args.key, longpress=args.hold >= 0.5)
            time.sleep(max(0.0, args.interval))
        result = {"android_keyevent": args.key, "repeat": args.repeat}
    else:
        backend.type_text(args.text)
        result = {"typed": len(args.text)}
    _print(result)


def register_parser(subparsers: Any) -> None:
    for command in ("list", "status", "snap", "tap", "swipe", "key", "text", "test"):
        parser = subparsers.add_parser(f"mumu-{command}", help=f"MuMu macOS ADB {command}")
        if command == "snap":
            parser.add_argument("--out", required=True)
            parser.add_argument("--roi", nargs=4, type=int)
            parser.add_argument("--scale", type=float, default=1.0)
            parser.add_argument("--grid", action="store_true")
            parser.add_argument("--grid-step", type=int, default=160)
        elif command == "tap":
            parser.add_argument("x", type=float)
            parser.add_argument("y", type=float)
            parser.add_argument("--hold", type=float, default=0.05)
            parser.add_argument("--repeat", type=int, default=1)
            parser.add_argument("--interval", type=float, default=0.08)
            parser.add_argument("--contact", type=int, default=0)
            parser.add_argument("--anchor", default="auto")
            parser.add_argument("--raw", action="store_true")
        elif command == "swipe":
            for coordinate in ("x1", "y1", "x2", "y2"):
                parser.add_argument(coordinate, type=float)
            parser.add_argument("--duration", type=float, default=0.35)
            parser.add_argument("--contact", type=int, default=0)
            parser.add_argument("--anchor", default="center")
            parser.add_argument("--raw", action="store_true")
        elif command == "key":
            parser.add_argument("key")
            parser.add_argument("--hold", type=float, default=0.05)
            parser.add_argument("--repeat", type=int, default=1)
            parser.add_argument("--interval", type=float, default=0.1)
        elif command == "text":
            parser.add_argument("text")
        elif command == "test":
            parser.add_argument("--frames", type=int, default=5)
            parser.add_argument("--out")
        parser.set_defaults(func=dispatch)
