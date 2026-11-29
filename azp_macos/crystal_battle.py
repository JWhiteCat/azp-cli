"""Run a verified crystal commission battle up to its unopened reward dialog."""

from __future__ import annotations

import math
from pathlib import Path
import time
from typing import Optional, Tuple

import cv2
import numpy as np
from PIL import Image

from . import actions, input_ctl, ocr_tpl
from .bridge import BridgeClient
from .coords import CanvasGeometry
from .crystal_ui import observe


CHEST_TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "hud_commission_chest.png"
_TEMPLATE_UI_SCALE = 550.0 / 1080.0


def find_chest_marker(image: Image.Image, geom: CanvasGeometry) -> Optional[Tuple[float, float]]:
    """Locate the white chest waypoint at the current HUD scale."""
    source = cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2GRAY)
    template = cv2.cvtColor(ocr_tpl.load_template(str(CHEST_TEMPLATE)), cv2.COLOR_RGB2GRAY)
    scale = geom.ui_scale / _TEMPLATE_UI_SCALE
    margin_x = max(1, round(65 * geom.ui_scale))
    top = max(1, round(80 * geom.ui_scale))
    bottom = min(source.shape[0], round(geom.height - 130 * geom.ui_scale))
    view = source[top:bottom, margin_x:geom.width - margin_x]
    best_score = 0.0
    best_point = None
    for adjustment in (0.92, 1.0, 1.08):
        width = max(3, round(template.shape[1] * scale * adjustment))
        height = max(3, round(template.shape[0] * scale * adjustment))
        if view.shape[0] < height or view.shape[1] < width:
            continue
        sample = cv2.resize(template, (width, height), interpolation=cv2.INTER_LINEAR)
        match = cv2.matchTemplate(view, sample, cv2.TM_CCOEFF_NORMED)
        _, score, _, position = cv2.minMaxLoc(match)
        if score > best_score:
            best_score = score
            best_point = (margin_x + position[0] + width / 2, top + position[1] + height / 2)
    return best_point if best_score >= 0.82 else None


def _check_cancel(abort_fn) -> None:
    if abort_fn is not None and abort_fn():
        raise RuntimeError("Crystal commission stopped because control was cancelled")


def _manual_attack(client: BridgeClient, cycle: int, abort_fn=None) -> None:
    """Send a short rotation after the caller has observed an active battle."""
    for _ in range(4):
        _check_cancel(abort_fn)
        input_ctl.click(client, 960, 540, anchor="center", hold=0.05)
        time.sleep(0.16)
    keys = ["e"]
    if cycle % 2 == 0:
        keys.append("q")
    if cycle % 3 == 0:
        keys.append("r")
    if cycle % 2 == 1:
        keys.append("shift")
    if cycle % 3 == 0:
        keys.extend((str((cycle // 3) % 3 + 1), "e"))
    for key in keys:
        _check_cancel(abort_fn)
        input_ctl.press_key(client, key, hold=0.05)


def play_battle(client: BridgeClient, timeout: float = 420.0, abort_fn=None) -> None:
    """Finish combat and stop at the reward dialog without claiming it.

    The caller verifies the selected commission before entry. Every action batch
    requires the challenge tracker, and automatic combat is enabled only when its
    F1 control is visible. First clears use a short manual rotation.
    """
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Battle timeout must be positive")
    deadline = time.monotonic() + timeout
    unknown_since = None
    auto_requested_at = None
    chest_wait_since = None
    auto_disabled_at = None
    approach_seconds = 0.0
    marker_misses = 0
    cycle = 0
    while time.monotonic() < deadline:
        _check_cancel(abort_fn)
        screen = observe(client)
        if screen.kind == "chest":
            return
        if screen.kind == "loading":
            unknown_since = None
            time.sleep(0.5)
            continue
        if screen.kind == "unknown":
            if unknown_since is None:
                unknown_since = time.monotonic()
            if time.monotonic() - unknown_since > 6:
                raise RuntimeError("The commission battle screen could not be recognized; inspect the game before retrying")
            time.sleep(0.5)
            continue
        if screen.kind != "battle":
            raise RuntimeError(f"Crystal commission left the battle unexpectedly ({screen.kind}); inspect the game before retrying")
        objective = screen.objective
        if any(word in objective for word in ("失败", "超时", "已结束")):
            raise RuntimeError("Crystal commission failed; inspect the team and retry the command")
        active_fight = any(word in objective for word in ("击败敌人", "击败敌方", "击败波次", "波次"))
        if not (active_fight or screen.challenge_complete or "调查" in objective):
            if unknown_since is None:
                unknown_since = time.monotonic()
            if time.monotonic() - unknown_since > 6:
                raise RuntimeError("The commission objective could not be read; inspect the game before retrying")
            time.sleep(0.5)
            continue
        unknown_since = None
        now = time.monotonic()
        if screen.auto_enabled:
            auto_requested_at = None
            if auto_disabled_at is not None:
                if now - auto_disabled_at > 5:
                    raise RuntimeError("Automatic combat did not stop while approaching the reward chest")
            elif screen.challenge_complete:
                if chest_wait_since is None:
                    chest_wait_since = now
                elif now - chest_wait_since > 20:
                    input_ctl.press_key(client, "f1")
                    auto_disabled_at = now
            time.sleep(1.0)
            continue
        if auto_requested_at is not None:
            if now - auto_requested_at > 5:
                raise RuntimeError("Automatic combat did not start after F1; inspect the game before retrying")
            time.sleep(0.5)
            continue
        if screen.auto_available and auto_disabled_at is None and not screen.challenge_complete:
            input_ctl.press_key(client, "f1")
            auto_requested_at = now
            time.sleep(0.5)
            continue
        if screen.challenge_complete:
            if screen.image is None:
                raise RuntimeError("The reward chest screen has no captured image; retry after inspecting the game")
            marker = find_chest_marker(screen.image, screen.geom)
            if marker is None:
                marker_misses += 1
                if marker_misses > 6:
                    raise RuntimeError("The reward chest waypoint could not be located; approach the chest and retry")
                input_ctl.turn(client, 650)
            else:
                marker_misses = 0
                x, y = marker
                if y > screen.geom.height * 0.70:
                    input_ctl.turn(client, 900)
                elif abs(x - screen.geom.width / 2) > screen.geom.width * 0.06:
                    angle = math.degrees(math.atan((x - screen.geom.width / 2) / (screen.geom.height * 0.866)))
                    input_ctl.turn(client, max(-900, min(900, angle * 10.8 * 0.85)))
                else:
                    result = actions.move(client, "w", sec=0.65, sprint=True, spam_f=True, abort_fn=abort_fn)
                    if result.get("aborted"):
                        raise RuntimeError("Crystal commission stopped because control was cancelled")
        elif "调查" in objective:
            if approach_seconds >= 6:
                raise RuntimeError("The commission start marker did not trigger; inspect the player's position")
            result = actions.move(client, "w", sec=0.65, sprint=True, abort_fn=abort_fn)
            if result.get("aborted"):
                raise RuntimeError("Crystal commission stopped because control was cancelled")
            approach_seconds += 0.65
        else:
            cycle += 1
            _manual_attack(client, cycle, abort_fn)
        time.sleep(0.15)
    raise RuntimeError("Crystal commission battle timed out; inspect the game and retry from its current screen")
