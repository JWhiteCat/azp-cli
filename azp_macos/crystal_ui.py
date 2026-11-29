"""Read the Crystal Extraction commission UI in native canvas coordinates."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Iterable, Optional, Sequence, Tuple

import numpy as np
import cv2
from PIL import Image

from . import ocr_tpl, vision, web_win
from .bridge import BridgeClient
from .coords import CanvasGeometry


@dataclass(frozen=True)
class Label:
    text: str
    box: Tuple[float, float, float, float]
    score: float = 1.0

    @property
    def center(self) -> Tuple[float, float]:
        x1, y1, x2, y2 = self.box
        return (x1 + x2) / 2, (y1 + y2) / 2


def _text(value: str) -> str:
    return re.sub(r"[\s\W_]+", "", value, flags=re.UNICODE).casefold()


_ALIASES = {
    "领取结算": ("领取结算", "领取并结算"),
    "不领取结算": ("不领取结算", "不领取并结算"),
    "再挑战": ("再挑战", "再次挑战"),
}

_COST_ANCHOR_PATTERN = (
    r"(?:需要消耗|需消耗|消耗|消費|消费|领取奖励|奖励需|需要消|需[^\d]{1,2}消|获取宝箱[^\d]{0,4}需)"
)
_COST_ANCHOR_RE = re.compile(_COST_ANCHOR_PATTERN)
_COST_INLINE_RE = re.compile(_COST_ANCHOR_PATTERN + r"[^\d]{0,8}(\d{1,4})(?!\d|\s*[/／倍])")


@dataclass
class Screen:
    kind: str
    geom: CanvasGeometry
    labels: Tuple[Label, ...] = ()
    stamina: Optional[int] = None
    cost: Optional[int] = None
    multiplier: Optional[int] = None
    crystal: bool = False
    difficulty: Optional[int] = None
    available_difficulties: Tuple[int, ...] = ()
    auto_enabled: bool = False
    auto_available: bool = False
    objective: str = ""
    challenge_started: bool = False
    challenge_complete: bool = False
    dropdown_open: bool = False
    image: Optional[Image.Image] = field(default=None, repr=False)

    def point(self, text: str) -> Optional[Tuple[float, float]]:
        """Return an observed exact label center, including the few known button variants."""
        choices = {_text(name) for name in _ALIASES.get(text, (text,))}
        candidates = [label for label in self.labels if _text(label.text) in choices]
        if text == "结晶萃取" and self.kind == "daily":
            # The right-side heading names the selected stage. The left card changes stages.
            candidates = [label for label in candidates if label.center[0] < self.geom.width * 0.6]
        if text == "领取结算" and self.kind == "chest":
            # OCR may drop the initial 不 on the neighbouring discard button.
            candidates = [label for label in candidates
                          if _within(label, self.geom, (1240, 706, 1540, 795), "center")]
        if not candidates:
            return None
        return max(candidates, key=lambda label: label.score).center

    def control(self, name: str) -> Optional[Tuple[float, float]]:
        """Return a control position only on the screen where it has been calibrated."""
        if name == "multiplier" and self.kind == "chest":
            return self.geom.map_point(1250, 410, anchor="center")
        return None

    def tier_point(self, tier: int) -> Optional[Tuple[float, float]]:
        if self.kind != "daily" or not self.crystal or tier not in self.available_difficulties:
            return None
        return self.geom.map_point(1444 + (tier - 1) * 66.7, 389, anchor="mr")

    def multiplier_option(self, count: int) -> Optional[Tuple[float, float]]:
        if self.kind != "chest" or not self.dropdown_open or count not in (1, 2, 3):
            return None
        # Labels are also read to establish that the menu is open. The three rows
        # keep these center-anchored positions at both 720p and wide Mac sizes.
        return self.geom.map_point(1250, (458, 502, 547)[count - 1], anchor="center")


def read_labels(image: Image.Image) -> Tuple[Label, ...]:
    """Run RapidOCR without stretching the frame, and keep output in native pixels."""
    rgb = image.convert("RGB")
    scale = min(2.0, max(1.0, 1920.0 / rgb.width))
    size = (round(rgb.width * scale), round(rgb.height * scale))
    if size != rgb.size:
        rgb = rgb.resize(size, Image.Resampling.BILINEAR)
    raw, _ = ocr_tpl.get_ocr()(np.asarray(rgb))
    labels = []
    for points, text, score in raw or ():
        if float(score) < 0.5:
            continue
        xs = [float(point[0]) / scale for point in points]
        ys = [float(point[1]) / scale for point in points]
        # Character UID text never participates in commission control.
        if min(ys) > image.height * 0.95 and min(xs) < image.width * 0.35:
            continue
        labels.append(Label(str(text).strip(), (min(xs), min(ys), max(xs), max(ys)), float(score)))
    return tuple(labels)


def _within(label: Label, geom: CanvasGeometry, box: Sequence[float], anchor: str) -> bool:
    x1, y1, x2, y2 = geom.map_box(*box, anchor=anchor)
    x, y = label.center
    return x1 <= x <= x2 and y1 <= y <= y2


def _tier_state(image: Image.Image, geom: CanvasGeometry, kind: str) -> Tuple[Optional[int], Tuple[int, ...]]:
    if kind not in ("daily", "prepare"):
        return None, ()
    array = np.asarray(image.convert("RGB"))
    scale = geom.ui_scale
    scores = []
    available = []
    glyphs = [ocr_tpl.load_template(f"crystal_tier_{name}")[:, :, 0] for name in ("locked", "i", "ii")]
    for tier in range(1, 7):
        x = (1444 if kind == "daily" else 570) + (tier - 1) * 66.7
        y = 389 if kind == "daily" else 320
        anchor = "mr" if kind == "daily" else "ml"
        cx, cy = geom.map_point(x, y, anchor=anchor)
        radius = max(3, round(28 * scale))
        x1, y1 = max(0, round(cx) - radius), max(0, round(cy) - radius)
        x2, y2 = min(image.width, round(cx) + radius + 1), min(image.height, round(cy) + radius + 1)
        patch = array[y1:y2, x1:x2].astype(np.int16)
        if not patch.size:
            scores.append(0.0)
            continue
        yy, xx = np.mgrid[y1:y2, x1:x2]
        distance = np.hypot(xx - cx, yy - cy)
        inner = distance <= 10 * scale
        low = np.minimum(patch[:, :, 0], patch[:, :, 1])
        gold = (low > 110) & (low - patch[:, :, 2] > 12)
        gold_score = float(gold[inner].mean()) if inner.any() else 0.0
        ring = (distance >= 18 * scale) & (distance < 21 * scale)
        inside = (distance >= 15 * scale) & (distance < 18 * scale)
        luminance = patch.mean(axis=2)
        ring_contrast = float(luminance[ring].mean() - luminance[inside].mean()) if ring.any() and inside.any() else 0.0
        # The selected ring briefly glows cyan after a click, before its numeral turns gold.
        scores.append(max(gold_score, ring_contrast / 150.0))
        glyph = np.asarray(image.crop(geom.map_box(x - 12, y - 18, x + 12, y + 18, anchor))
                           .convert("L").resize((24, 36)))
        similarities = [float(cv2.matchTemplate(glyph, reference, cv2.TM_CCOEFF_NORMED).max())
                        for reference in glyphs]
        if tier in (1, 2) and similarities[tier] >= 0.84 and similarities[tier] - similarities[0] >= 0.1:
            available.append(tier)
    best = int(np.argmax(scores))
    runners = [score for index, score in enumerate(scores) if index != best]
    if scores[best] >= 0.12 and scores[best] - max(runners) >= 0.06 and best + 1 in available:
        return best + 1, tuple(available)
    return None, tuple(available)


def _parse_stamina(items: Sequence[Label], geom: CanvasGeometry) -> Optional[int]:
    for label in items:
        if label.center[0] < geom.width * 0.75 or label.center[1] > geom.height * 0.15:
            continue
        match = re.search(r"(?<!\d)(\d{1,4})\s*[/／]\s*(\d{1,3})(?!\d)", label.text)
        if not match:
            continue
        current, maximum = int(match.group(1)), int(match.group(2))
        if maximum > 0 and 0 <= current <= 9999:
            return current
    return None


def _parse_cost(items: Sequence[Label], geom: CanvasGeometry, kind: str) -> Optional[int]:
    for label in items:
        if kind == "chest" and not _within(label, geom, (430, 350, 1110, 446), "center"):
            continue
        match = _COST_INLINE_RE.search(label.text)
        if match:
            amount = int(match.group(1))
            if 0 < amount <= 900:
                return amount
    # Full-frame OCR occasionally splits off the numeric cost after its icon.
    if kind == "chest":
        row = sorted((label for label in items if _within(label, geom, (430, 365, 1110, 435), "center")),
                     key=lambda label: label.center[0])
        match = _COST_INLINE_RE.search(" ".join(label.text for label in row))
        if match:
            amount = int(match.group(1))
            if 0 < amount <= 900:
                return amount
    if kind in ("daily", "prepare"):
        for label in items:
            if not _COST_ANCHOR_RE.search(label.text):
                continue
            adjacent = [other for other in items if other.center[0] > label.box[2]
                        and other.center[0] - label.box[2] < 140 * geom.ui_scale
                        and abs(other.center[1] - label.center[1]) < 18 * geom.ui_scale]
            if not adjacent:
                continue
            nearest = min(adjacent, key=lambda item: item.center[0])
            amount = re.search(r"(?<!\d)(\d{1,3})(?!\d|\s*[/／倍])", nearest.text)
            if amount and 0 < int(amount.group(1)) <= 300:
                return int(amount.group(1))
    return None


def parse_screen(
    image: Image.Image,
    geom: Optional[CanvasGeometry] = None,
    labels: Optional[Iterable[Label]] = None,
) -> Screen:
    """Classify an already captured frame. Supplying labels allows offline validation."""
    image = image.convert("RGB")
    geom = geom or vision.geom_from_array(image)
    items = tuple(read_labels(image) if labels is None else labels)
    joined = " ".join(label.text for label in items)
    normalized = {_text(label.text) for label in items}
    def has(value: str) -> bool:
        return _text(value) in normalized

    hud = vision.analyze_frame(image, geom)
    objective_labels = [label.text for label in items if label.center[0] < geom.width * 0.35
                        and label.center[1] < geom.height * 0.25]
    objective = " ".join(objective_labels)
    objective_known = any(word in objective for word in ("前往调查", "击败敌人", "击败敌方", "击败波次", "打开宝箱", "领取任务奖励"))

    if "打开宝箱" in joined and any(word in joined for word in ("领取结算", "领取并结算", "倍领取")):
        kind = "chest"
    elif any(has(word) for word in ("再挑战", "再次挑战")) and (has("返回") or "RESULTS" in joined.upper()):
        kind = "results"
    elif has("开始委托"):
        kind = "prepare"
    elif has("单人挑战") and has("多人挑战"):
        kind = "daily"
    elif ((has("日常委托") and (has("地区委托") or "主线委托" in joined))
          or (has("委托") and has("地区委托") and has("星协集会"))):
        kind = "hub"
    elif objective_known or ("挑战目标" in objective and not hud["loading"]):
        kind = "battle"
    elif "开始旅程" in joined or "点击开始" in joined:
        kind = "title"
    elif hud["in_world_hud"] or vision.is_home_ranch(image, geom):
        kind = "world"
    elif hud["loading"]:
        kind = "loading"
    else:
        kind = "unknown"

    stamina = _parse_stamina(items, geom)
    cost = _parse_cost(items, geom, kind)

    dropdown_labels = []
    multiplier = None
    for label in items:
        match = re.search(r"(?:消耗|消費|消费)?\s*([123])\s*倍[领領]取", label.text)
        if not match or kind != "chest":
            continue
        if _within(label, geom, (1120, 385, 1375, 434), "center"):
            multiplier = int(match.group(1))
        elif _within(label, geom, (1120, 435, 1375, 575), "center"):
            dropdown_labels.append(int(match.group(1)))

    crystal = False
    difficulty, available_difficulties = _tier_state(image, geom, kind)
    if kind == "daily":
        crystal = any("结晶萃取" in label.text and label.center[0] > geom.width * 0.65
                      and label.center[1] < geom.height * 0.45 for label in items)
    elif kind in ("prepare", "results"):
        crystal = any("结晶萃取" in label.text and label.center[1] < geom.height * 0.4 for label in items)

    auto_enabled = any("自动战斗中" in label.text and _within(label, geom, (700, 820, 1200, 940), "bc") for label in items)
    auto_available = auto_enabled or any(re.fullmatch(r"F\s*1", label.text.strip(), re.IGNORECASE)
                                         and label.center[0] > geom.width * 0.85
                                         and label.center[1] < geom.height * 0.22 for label in items)
    if not auto_available and kind == "battle" and labels is None:
        keycap = image.crop(geom.map_box(1810, 55, 1910, 145, anchor="tr")).resize((200, 180))
        key_labels, _ = ocr_tpl.get_ocr()(np.asarray(keycap))
        auto_available = any(re.fullmatch(r"F\s*1", str(item[1]).strip(), re.IGNORECASE)
                             for item in key_labels or ())
    complete = kind in ("chest", "results") or any(word in objective for word in ("打开宝箱", "领取任务奖励"))
    return Screen(
        kind=kind, geom=geom, labels=items, stamina=stamina, cost=cost, multiplier=multiplier,
        crystal=crystal, difficulty=difficulty, available_difficulties=available_difficulties,
        auto_enabled=auto_enabled, auto_available=auto_available,
        objective=objective, challenge_started=kind == "battle" and any(word in objective for word in ("击败", "波次")),
        challenge_complete=complete, dropdown_open=len(set(dropdown_labels)) >= 2,
        image=image,
    )


def observe(client: BridgeClient) -> Screen:
    image, geom = web_win.capture_canvas_pil(client)
    return parse_screen(image, geom)
