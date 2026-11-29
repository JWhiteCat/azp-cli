"""Backwards-compatible re-export shim for ``azp._compat``."""

from __future__ import annotations

from azp._compat import (
    _NDImageShim,
    _SignalShim,
    _struct_kernel,
    ndimage,
    signal,
)

__all__ = [
    "_NDImageShim",
    "_SignalShim",
    "_struct_kernel",
    "ndimage",
    "signal",
]
