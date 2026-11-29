"""High-speed Web Canvas CV minigame solvers (Zuzanka Ladder, Mount Race, Cabbage Chicken)."""

from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from .bridge import BridgeClient
from .coords import CanvasGeometry
from . import detector as det_mod
from . import input_ctl
from . import vision
from .web_win import capture_canvas_np, capture_roi_np, get_canvas_geometry


class FastWebROIGrabber:
    """~150Hz offscreen <canvas> ROI grabber (replaces Win32 GDI BitBlt FastROIGrabber)."""

    def __init__(self, client: BridgeClient, x1: int, y1: int, x2: int, y2: int, quality: float = 0.78) -> None:
        self.client = client
        self.x1 = int(x1)
        self.y1 = int(y1)
        self.x2 = int(x2)
        self.y2 = int(y2)
        self.quality = quality

    def grab(self) -> np.ndarray:
        return capture_roi_np(self.client, self.x1, self.y1, self.x2, self.y2, quality=self.quality)


def detect_zuzanka_bird_x(roi: np.ndarray) -> Optional[float]:
    """Return golden carrying bird X median inside the upper-arc ROI, or None."""
    r = roi[:, :, 0].astype(np.int16)
    g = roi[:, :, 1].astype(np.int16)
    b = roi[:, :, 2].astype(np.int16)
    mask = (r > 220) & (g > 165) & (b < 125) & ((r - b) > 105)
    ys, xs = np.where(mask)
    if len(xs) < 12:
        return None
    return float(np.median(xs))


def solve_zuzanka(
    client: BridgeClient,
    max_drops: int = 12,
    lead: float = 0.23,
    settle: float = 2.15,
    tol: float = 12.0,
    timeout_per_drop: float = 10.0,
    target_x: float = 960.0,
) -> Dict[str, Any]:
    """Real-time (~150Hz canvas ROI) CV solver for 搭建祖赞卡之梯 (fires F to drop totem dead-center)."""
    geom: CanvasGeometry = get_canvas_geometry(client)
    x1, y1, x2, y2 = geom.map_box(420, 70, 1500, 330, anchor="tc")
    target_cx = geom.map_point(target_x, 0.0, anchor="tc")[0] - x1
    tol_scaled = tol * geom.ui_scale
    grabber = FastWebROIGrabber(client, x1, y1, x2, y2, quality=0.78)

    drops: List[Dict[str, Any]] = []
    frame_times: List[float] = []

    for drop_idx in range(max_drops):
        full, fg = capture_canvas_np(client)
        if vision.analyze_frame(full, fg)["in_world_hud"]:
            break

        prev_x: Optional[float] = None
        prev_t: Optional[float] = None
        vx_ema: Optional[float] = None
        t_start = time.perf_counter()
        dropped = False

        while (time.perf_counter() - t_start) < timeout_per_drop:
            t0 = time.perf_counter()
            roi = grabber.grab()
            t1 = time.perf_counter()
            frame_times.append((t1 - t0) * 1000.0)

            bx = detect_zuzanka_bird_x(roi)
            if bx is None:
                if (t1 - t_start) > 2.5:
                    break
                continue

            if prev_x is not None and prev_t is not None:
                dt = max(1e-3, t1 - prev_t)
                inst_vx = (bx - prev_x) / dt
                if abs(inst_vx) < 2200:
                    vx_ema = inst_vx if vx_ema is None else (0.45 * inst_vx + 0.55 * vx_ema)
                    if (t1 - t_start) > 0.15:
                        pred_x = bx + vx_ema * lead
                        err = pred_x - target_cx
                        if abs(err) <= tol_scaled and abs(vx_ema) > 30.0:
                            input_ctl.press_key(client, "f", hold=0.03)
                            drops.append(
                                {
                                    "drop": drop_idx + 1,
                                    "bird_x": round(bx + x1, 1),
                                    "vx": round(vx_ema, 1),
                                    "pred_err_px": round(err, 1),
                                }
                            )
                            dropped = True
                            break

            prev_x = bx
            prev_t = t1

        if not dropped:
            break
        time.sleep(settle)

    avg_ms = sum(frame_times) / len(frame_times) if frame_times else 0.0
    return {
        "ok": True,
        "drops_completed": len(drops),
        "avg_frame_ms": round(avg_ms, 2),
        "approx_hz": round(1000.0 / avg_ms, 1) if avg_ms > 0 else 0.0,
        "drops": drops,
    }


def _maybe_load_yolo(model_path: Optional[str]) -> Optional[det_mod.YoloOnnxDetector]:
    if model_path:
        return det_mod.YoloOnnxDetector(model_path=model_path)
    if det_mod.is_onnxruntime_available() and os.path.isfile(det_mod.DEFAULT_MODEL_PATH):
        return det_mod.YoloOnnxDetector(model_path=det_mod.DEFAULT_MODEL_PATH)
    return None


def find_race_waypoint(
    rgb: np.ndarray,
    x_offset: int = 80,
    y_offset: int = 130,
    yolo: Optional[det_mod.YoloOnnxDetector] = None,
) -> Optional[Tuple[float, float, int]]:
    """Locate a waypoint in an ROI, returning its full-frame center and area."""
    if yolo is not None:
        dets, _ = yolo.detect_rgb(rgb, classes=("race_ring",))
    else:
        dets = det_mod.detect_race_rings_cv(rgb, roi=(0, 0, rgb.shape[1], rgb.shape[0]))
    if not dets:
        return None
    d = dets[0]
    return (x_offset + d.cx, y_offset + d.cy, int(d.w * d.h))


def solve_race(
    client: BridgeClient,
    max_sec: float = 65.0,
    gain: float = 0.35,
    restart: bool = False,
    sprint: bool = True,
    model_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Real-time (~25Hz Web Canvas ROI) steering solver for 坐骑挑战 (ONNX YOLO or anti-crystal CV)."""
    yolo = _maybe_load_yolo(model_path)
    if restart:
        input_ctl.press_key(client, "p", hold=0.06)
        time.sleep(5.5)

    geom = get_canvas_geometry(client)
    x1, y1, x2, y2 = geom.map_box(80, 130, 1840, 780, anchor="stretch")
    center_x = geom.width * 0.5
    grabber = FastWebROIGrabber(client, x1, y1, x2, y2, quality=0.75)

    t0 = time.time()
    frames = 0
    seen_frames = 0
    missed_streak = 0
    last_err = 0.0
    next_dash = t0 + 1.2
    next_hud_chk = t0 + 2.5

    input_ctl.key_down(client, "w")
    if sprint:
        time.sleep(0.04)
        input_ctl.key_down(client, "shift")

    try:
        while (time.time() - t0) < max_sec:
            now = time.time()
            rgb = grabber.grab()
            frames += 1

            waypoint = find_race_waypoint(rgb, x1, y1, yolo=yolo)
            if waypoint is not None:
                seen_frames += 1
                missed_streak = 0
                cx, _, _ = waypoint
                err_x = cx - center_x
                last_err = err_x
                if abs(err_x) > 18.0:
                    step_dx = max(-240.0, min(240.0, err_x * gain))
                    input_ctl.turn(client, step_dx, 0.0, steps=max(1, int(abs(step_dx) // 55) + 1), step_ms=8)
                if abs(err_x) < 150.0 and now >= next_dash:
                    input_ctl.press_key(client, "e", hold=0.04)
                    next_dash = now + 3.8
            else:
                missed_streak += 1
                if 6 <= missed_streak <= 45:
                    sweep = 150.0 if last_err >= 0 else -150.0
                    input_ctl.turn(client, sweep, 0.0, steps=3, step_ms=8)
                elif missed_streak > 65:
                    break

            if now >= next_hud_chk:
                full, fg = capture_canvas_np(client)
                if not vision.analyze_frame(full, fg)["in_world_hud"]:
                    break
                next_hud_chk = now + 1.8

            time.sleep(0.025)
    finally:
        if sprint:
            input_ctl.key_up(client, "shift")
        input_ctl.key_up(client, "w")

    return {
        "ok": True,
        "detector": "onnx_yolo" if yolo is not None else "cv_race_v2",
        "elapsed": round(time.time() - t0, 2),
        "frames": frames,
        "seen_frames": seen_frames,
        "missed_streak": missed_streak,
    }


def solve_cabbage(
    client: BridgeClient,
    max_sec: float = 48.0,
    gain: float = 0.34,
    model_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Real-time (~25Hz Web Canvas ROI) seed chaser for 变身菜鸡 (R-sonar blue badges + lime glow + Space/Ctrl)."""
    # The published model has no cabbage recall. Explicit models can augment CV,
    # and a missed model frame still uses sonar/lime detections.
    yolo = det_mod.YoloOnnxDetector(model_path=model_path) if model_path else None
    geom = get_canvas_geometry(client)
    x1, y1, x2, y2 = geom.map_box(140, 140, 1780, 880, anchor="stretch")
    center_x = geom.width * 0.5
    hi_y = geom.height * (470.0 / 1080.0)
    lo_y = geom.height * (640.0 / 1080.0)
    grabber = FastWebROIGrabber(client, x1, y1, x2, y2, quality=0.75)

    t0 = time.time()
    frames = 0
    seen_frames = 0
    missed_streak = 0
    last_err = 0.0
    next_hop = t0 + 0.9
    next_sonar = t0 + 0.4

    input_ctl.key_down(client, "w")
    try:
        while (time.time() - t0) < max_sec:
            now = time.time()
            rgb = grabber.grab()
            frames += 1

            if yolo is not None:
                dets, _ = yolo.detect_rgb(rgb, classes=("cabbage_seed",))
            else:
                dets = []
            if not dets:
                dets = det_mod.detect_cabbage_seeds_cv(rgb, roi=(0, 0, rgb.shape[1], rgb.shape[0]))

            if dets:
                seen_frames += 1
                missed_streak = 0
                best = max(dets, key=lambda d: (y1 + d.cy) - 0.35 * abs((x1 + d.cx) - center_x))
                cx = x1 + best.cx
                cy = y1 + best.cy
                err_x = cx - center_x
                last_err = err_x
                if abs(err_x) > 18.0:
                    step_dx = max(-240.0, min(240.0, err_x * gain))
                    input_ctl.turn(client, step_dx, 0.0, steps=max(1, int(abs(step_dx) // 55) + 1), step_ms=8)
                if cy < hi_y and now >= next_hop:
                    input_ctl.press_key(client, "space", hold=0.18)
                    next_hop = now + 0.30
                elif cy > lo_y and now >= next_hop:
                    input_ctl.press_key(client, "ctrl", hold=0.18)
                    next_hop = now + 0.30
                if now >= next_sonar:
                    input_ctl.press_key(client, "r", hold=0.05)
                    next_sonar = now + 2.4
            else:
                missed_streak += 1
                if now >= next_sonar:
                    input_ctl.press_key(client, "r", hold=0.05)
                    next_sonar = now + 2.4
                if 6 <= missed_streak <= 65:
                    sweep = 160.0 if last_err >= 0 else -160.0
                    input_ctl.turn(client, sweep, 0.0, steps=3, step_ms=8)
                elif missed_streak > 85:
                    break
            time.sleep(0.025)
    finally:
        input_ctl.key_up(client, "w")

    return {
        "ok": True,
        "detector": "onnx_yolo" if yolo is not None else "cv_cabbage_badge",
        "elapsed": round(time.time() - t0, 2),
        "frames": frames,
        "seen_frames": seen_frames,
    }
