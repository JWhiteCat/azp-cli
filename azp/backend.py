"""Lightweight, zero-Win32 active backend registry and protocol for AZP.

Replaces implicit ``sys.modules.get("azp.cloud")`` service-locator lookups so
window capture, input injection, minigames, and navigation layers can query
the active execution backend (default PC vs CloudShell or custom test doubles)
without circular imports or platform-specific side effects.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterable, Iterator, Optional, Protocol, Tuple, Union, runtime_checkable


@runtime_checkable
class BackendProtocol(Protocol):
    """Structural contract implemented by pluggable capture & input backends (e.g. CloudBackend)."""

    def find_window(self, auto_launch: Optional[bool] = None, wait_timeout: float = 30.0) -> Any: ...

    def capture(
        self,
        roi: Optional[Tuple[int, int, int, int]] = None,
        scale: float = 1.0,
        grid: bool = False,
        grid_step: int = 160,
        save_path: Optional[str] = None,
        gw: Any = None,
        logical_roi: bool = False,
    ) -> Any: ...

    def key_down(self, key: Union[str, int], gw: Any = None) -> bool: ...

    def key_up(self, key: Union[str, int], gw: Any = None) -> bool: ...

    def key_press(
        self,
        key: Union[str, int],
        hold: float = 0.06,
        repeat: int = 1,
        interval: float = 0.10,
        after: float = 0.04,
        gw: Any = None,
    ) -> bool: ...

    def hold_keys(self, keys: Iterable[Union[str, int]], duration: float, gw: Any = None) -> bool: ...

    def release_movement_keys(self, gw: Any = None) -> None: ...

    def type_text(self, text: str, char_delay: float = 0.005, gw: Any = None) -> bool: ...

    def move_to(self, x: float, y: float, *, normalized: bool = False, gw: Any = None) -> bool: ...

    def mouse_button(
        self,
        button: str = "left",
        down: bool = True,
        x: Optional[float] = None,
        y: Optional[float] = None,
        *,
        normalized: bool = False,
        gw: Any = None,
    ) -> bool: ...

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
        gw: Any = None,
    ) -> bool: ...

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
        gw: Any = None,
    ) -> bool: ...

    def scroll(
        self,
        delta: int,
        x: Optional[float] = None,
        y: Optional[float] = None,
        *,
        horizontal: bool = False,
        normalized: bool = False,
        gw: Any = None,
    ) -> bool: ...

    def mouse_move_rel(
        self,
        dx: int,
        dy: int = 0,
        *,
        steps: Optional[int] = None,
        step_delay: Optional[float] = None,
        gw: Any = None,
    ) -> bool: ...


_ACTIVE_BACKEND: Optional[BackendProtocol] = None


def get_active_backend() -> Optional[BackendProtocol]:
    """Return the process-wide active backend, or ``None`` for default native PC mode."""
    return _ACTIVE_BACKEND


def set_active_backend(backend: Optional[BackendProtocol]) -> None:
    """Set or clear the process-wide active backend."""
    global _ACTIVE_BACKEND
    _ACTIVE_BACKEND = backend


@contextmanager
def use_backend(backend: Optional[BackendProtocol]) -> Iterator[Optional[BackendProtocol]]:
    """Temporarily activate a backend and restore the previous one on exit."""
    prev = get_active_backend()
    set_active_backend(backend)
    try:
        yield backend
    finally:
        set_active_backend(prev)


def is_cloud_active() -> bool:
    """Return ``True`` when a cloud execution backend is currently active."""
    backend = _ACTIVE_BACKEND
    if backend is None:
        return False
    return bool(getattr(backend, "is_cloud", True))


__all__ = [
    "BackendProtocol",
    "get_active_backend",
    "is_cloud_active",
    "set_active_backend",
    "use_backend",
]
