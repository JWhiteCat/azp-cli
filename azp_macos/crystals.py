"""Spend available stamina on verified Crystal Extraction commission rewards."""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Callable, Optional

from . import crystal_ui, input_ctl
from .bridge import BridgeClient
from .crystal_battle import play_battle
from .crystal_ui import Screen

COST = 30  # Both supported difficulties show this price per reward.


@dataclass
class CrystalRun:
    client: BridgeClient
    initial: Optional[int] = None
    balance: Optional[int] = None
    rounds: list = field(default_factory=list)
    pending: Optional[dict] = None

    def wait(self, predicate: Callable[[Screen], bool], expected: str, timeout: float = 18) -> Screen:
        deadline = time.monotonic() + timeout
        while True:
            screen = crystal_ui.observe(self.client)
            if predicate(screen):
                return screen
            if time.monotonic() >= deadline:
                raise RuntimeError(f"等待{expected}超时，最后识别到 {screen.kind}。请检查游戏画面。")
            time.sleep(0.45)

    def click(self, screen: Screen, point, label: str) -> None:
        if point is None:
            raise RuntimeError(f"在 {screen.kind} 页面未识别到「{label}」。")
        input_ctl.click(self.client, *point, raw=True, geom=screen.geom)

    def button(self, screen: Screen, label: str) -> None:
        self.click(screen, screen.point(label), label)

    def daily(self) -> Screen:
        return self.wait(lambda s: s.kind == "daily" and s.stamina is not None,
                         "日常委托和体力余额", timeout=65)

    def enter_menu(self) -> Screen:
        screen = self.wait(lambda s: s.kind not in ("loading", "unknown", "title"), "游戏界面", timeout=65)
        if screen.kind == "prepare":
            input_ctl.press_key(self.client, "esc")
            return self.daily()
        if screen.kind == "results" and screen.crystal:
            self.button(screen, "返回")
            return self.daily()
        if screen.kind == "world":
            input_ctl.press_key(self.client, "f4")
            screen = self.wait(lambda s: s.kind in ("hub", "daily"), "委托界面")
        if screen.kind == "hub":
            if screen.point("日常委托") is None:
                self.button(screen, "地区委托")
                screen = self.wait(lambda s: s.kind == "hub" and s.point("日常委托") is not None, "地区委托")
            self.button(screen, "日常委托")
        elif screen.kind != "daily":
            raise RuntimeError("请先返回家园、大世界或日常委托界面，再运行 farm-crystal。")
        return self.daily()

    def prepare(self, screen: Screen) -> Screen:
        if not screen.crystal:
            if screen.point("结晶萃取") is None:
                self.button(screen, "基础材料")
                screen = self.wait(lambda s: s.kind == "daily" and s.point("结晶萃取") is not None, "结晶萃取卡片")
            self.button(screen, "结晶萃取")
        screen = self.wait(lambda s: s.kind == "daily" and s.crystal
                           and (s.tier_point(1) is not None or s.tier_point(2) is not None), "结晶萃取难度")
        desired = 2 if screen.tier_point(2) is not None else 1
        if screen.difficulty != desired:
            self.click(screen, screen.tier_point(desired), f"难度 {desired}")
            screen = self.wait(lambda s: s.kind == "daily" and s.crystal and s.difficulty == desired, "选中的难度")
        self.button(screen, "单人挑战")
        return self.wait(lambda s: (s.kind == "prepare" and s.crystal and s.difficulty == desired
                                    and s.stamina is not None and s.cost == COST), "结晶萃取备战与单份体力消耗")

    def reward(self) -> Screen:
        def readable(s: Screen) -> bool:
            return (s.kind == "chest" and s.stamina is not None and s.multiplier in (1, 2, 3)
                    and s.cost == s.multiplier * COST and s.point("领取结算") is not None)
        return self.wait(readable, "宝箱余额、倍率、价格及领取按钮")

    def settle(self, difficulty: int, available: int, started: float) -> Screen:
        chest = self.reward()
        # Regen can tick during a battle. A lower balance before claiming, or a large
        # jump, means the reading is unreliable or something else spent stamina.
        count = min(3, chest.stamina // COST)
        if difficulty == 1 and not self.rounds:
            count = min(count, 1)  # Check whether the first clear unlocked tier II.
        if count < 1:
            raise RuntimeError("可用体力不足以领取本场奖励。")
        if chest.multiplier != count or chest.dropdown_open:
            if not chest.dropdown_open:
                self.click(chest, chest.control("multiplier"), "领取倍率")
                chest = self.wait(lambda s: s.kind == "chest" and s.dropdown_open, "倍率选项")
            self.click(chest, chest.multiplier_option(count), f"{count} 倍领取")
        chest = self.wait(lambda s: (s.kind == "chest" and not s.dropdown_open and s.multiplier == count
                                     and s.cost == count * COST and s.stamina is not None
                                     and s.stamina >= s.cost and s.point("领取结算") is not None), "确认后的领取价格")
        if not available <= chest.stamina <= available + 1 + int((time.monotonic() - started) / 60):
            raise RuntimeError("确认领取时体力读数发生异常变化，已停止。")
        self.pending = {"difficulty": difficulty, "multiplier": count, "cost": chest.cost,
                        "stamina_at_chest": chest.stamina}
        self.balance = None
        paid_at = time.monotonic()
        self.button(chest, "领取结算")  # One submission. A delayed result must never trigger a retry.
        result = self.wait(lambda s: s.kind == "results" and s.point("返回") is not None, "结算结果", timeout=60)
        self.button(result, "返回")
        menu = self.daily()
        expected = chest.stamina - chest.cost
        # A returning menu can briefly show its cached, pre-claim balance.
        for attempt in range(3):
            self.balance = menu.stamina
            if expected <= menu.stamina <= expected + 1 + int((time.monotonic() - paid_at) / 60):
                break
            if attempt == 2:
                raise RuntimeError("结算后余额与宝箱消耗不符，请在游戏中核实本次领取。")
            time.sleep(0.5)
            menu = self.daily()
        self.rounds.append({**self.pending, "stamina_after": menu.stamina})
        self.pending = None
        return menu

    def run(self, progress: Optional[Callable[[str], None]] = None) -> dict:
        error = None
        try:
            menu = self.enter_menu()
            self.initial = self.balance = menu.stamina
            while menu.stamina >= COST:
                ready = self.prepare(menu)
                if ready.stamina < COST:
                    raise RuntimeError("备战界面的可用体力不足。")
                if progress:
                    progress(f"开始结晶萃取难度 {ready.difficulty}，体力 {ready.stamina}。")
                started = time.monotonic()
                self.button(ready, "开始委托")
                self.wait(lambda s: s.kind == "battle", "委托挑战目标", timeout=75)
                play_battle(self.client)
                menu = self.settle(ready.difficulty, ready.stamina, started)
                if progress:
                    progress(f"第 {len(self.rounds)} 场已结算，消耗 {self.rounds[-1]['cost']}，剩余 {menu.stamina}。")

            input_ctl.press_key(self.client, "esc")
            screen = self.wait(lambda s: s.kind in ("hub", "world"), "离开日常委托")
            if screen.kind == "hub":
                input_ctl.press_key(self.client, "esc")
                self.wait(lambda s: s.kind == "world", "家园或大世界", timeout=45)
        except (RuntimeError, OSError, ValueError) as exc:
            error = str(exc)
        return {
            "ok": error is None,
            "error": error,
            "stamina_before": self.initial,
            "stamina_after": self.balance,
            "stamina_spent": sum(r["cost"] for r in self.rounds),
            "runs": len(self.rounds),
            "settlements": self.rounds,
            "unverified_claim": self.pending,
        }
