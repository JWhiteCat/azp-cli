"""OpenCV/NumPy compatibility shim for scipy.ndimage and scipy.signal.

Allows pure vision/navmesh/ocr_tpl/detector modules to run with zero scipy dependency
while using fast OpenCV C++ / NumPy FFT kernels (and transparently deferring to
scipy if installed).
"""

from __future__ import annotations

from typing import Optional, Sequence, Tuple, Union

import cv2
import numpy as np


def _struct_kernel(structure: Optional[np.ndarray]) -> np.ndarray:
    if structure is None:
        return np.array([[0, 1, 0], [1, 1, 1], [0, 1, 0]], dtype=np.uint8)
    return (np.asarray(structure) != 0).astype(np.uint8)


class _NDImageShim:
    @staticmethod
    def distance_transform_edt(mask: np.ndarray) -> np.ndarray:
        """Exact 2D Euclidean distances to background, including SciPy's empty-background case."""
        u8 = (np.asarray(mask) != 0).astype(np.uint8)
        if u8.ndim != 2:
            raise ValueError("The OpenCV EDT fallback requires a 2D array")
        if u8.size == 0:
            return np.empty(u8.shape, dtype=np.float64)
        if u8.all():
            # ndimage treats (-1, 0) as the background site when the array has no zeros.
            yy, xx = np.indices(u8.shape, dtype=np.float64)
            return np.hypot(yy + 1.0, xx)
        return cv2.distanceTransform(u8, cv2.DIST_L2, cv2.DIST_MASK_PRECISE).astype(np.float64)

    @staticmethod
    def label(mask: np.ndarray, structure: Optional[np.ndarray] = None) -> Tuple[np.ndarray, int]:
        u8 = (np.asarray(mask) != 0).astype(np.uint8)
        conn = 8 if (structure is not None and np.asarray(structure).sum() > 5) else 4
        n_labels, labels = cv2.connectedComponents(u8, connectivity=conn)
        return labels.astype(np.int32), int(max(0, n_labels - 1))

    @staticmethod
    def binary_dilation(
        mask: np.ndarray, structure: Optional[np.ndarray] = None, iterations: int = 1
    ) -> np.ndarray:
        u8 = (np.asarray(mask) != 0).astype(np.uint8)
        out = cv2.dilate(u8, _struct_kernel(structure), iterations=max(1, int(iterations)))
        return out.astype(bool)

    @staticmethod
    def binary_erosion(
        mask: np.ndarray, structure: Optional[np.ndarray] = None, iterations: int = 1
    ) -> np.ndarray:
        u8 = (np.asarray(mask) != 0).astype(np.uint8)
        out = cv2.erode(
            u8,
            _struct_kernel(structure),
            iterations=max(1, int(iterations)),
            borderType=cv2.BORDER_CONSTANT,
            borderValue=0,
        )
        return out.astype(bool)

    @staticmethod
    def binary_closing(
        mask: np.ndarray, structure: Optional[np.ndarray] = None, iterations: int = 1
    ) -> np.ndarray:
        d = _NDImageShim.binary_dilation(mask, structure=structure, iterations=iterations)
        return _NDImageShim.binary_erosion(d, structure=structure, iterations=iterations)

    @staticmethod
    def binary_opening(
        mask: np.ndarray, structure: Optional[np.ndarray] = None, iterations: int = 1
    ) -> np.ndarray:
        e = _NDImageShim.binary_erosion(mask, structure=structure, iterations=iterations)
        return _NDImageShim.binary_dilation(e, structure=structure, iterations=iterations)

    @staticmethod
    def gaussian_filter(arr: np.ndarray, sigma: float = 1.0) -> np.ndarray:
        src = np.asarray(arr, dtype=np.float32)
        if sigma <= 0:
            return src
        return cv2.GaussianBlur(
            src, (0, 0), sigmaX=float(sigma), sigmaY=float(sigma), borderType=cv2.BORDER_REFLECT
        )

    @staticmethod
    def uniform_filter(arr: np.ndarray, size: int = 3) -> np.ndarray:
        src = np.asarray(arr, dtype=np.float32)
        k = max(1, int(size))
        return cv2.blur(src, (k, k), borderType=cv2.BORDER_REFLECT)

    @staticmethod
    def sobel(arr: np.ndarray, axis: int = -1) -> np.ndarray:
        src = np.asarray(arr, dtype=np.float32)
        ax = axis if axis >= 0 else src.ndim + axis
        if ax == 0:
            return cv2.Sobel(src, cv2.CV_32F, 0, 1, ksize=3, borderType=cv2.BORDER_REFLECT)
        return cv2.Sobel(src, cv2.CV_32F, 1, 0, ksize=3, borderType=cv2.BORDER_REFLECT)

    @staticmethod
    def sum(
        input: np.ndarray,
        labels: Optional[np.ndarray] = None,
        index: Optional[Union[int, Sequence[int], np.ndarray]] = None,
    ) -> Union[float, np.ndarray]:
        arr = np.asarray(input, dtype=np.float64)
        if labels is None:
            return float(arr.sum())
        lbl = np.asarray(labels, dtype=np.int64)
        if index is None:
            return float(arr[lbl > 0].sum())
        if np.isscalar(index):
            return float(arr[lbl == int(index)].sum())
        idx_arr = np.asarray(index, dtype=np.int64)
        max_id = int(max(lbl.max(initial=0), idx_arr.max(initial=0)))
        flat_lbl = lbl.ravel()
        flat_val = arr.ravel()
        valid = flat_lbl >= 0
        sums = np.bincount(flat_lbl[valid], weights=flat_val[valid], minlength=max_id + 1)
        return sums[idx_arr]


class _SignalShim:
    @staticmethod
    def fftconvolve(in1: np.ndarray, in2: np.ndarray, mode: str = "full") -> np.ndarray:
        a = np.asarray(in1, dtype=np.float64)
        b = np.asarray(in2, dtype=np.float64)
        s1 = np.array(a.shape)
        s2 = np.array(b.shape)
        full_shape = s1 + s2 - 1
        fshape = [1 << int(np.ceil(np.log2(max(1, int(x))))) for x in full_shape]
        ret = np.fft.irfftn(np.fft.rfftn(a, fshape) * np.fft.rfftn(b, fshape), fshape)
        slices = tuple(slice(0, int(x)) for x in full_shape)
        ret = ret[slices]
        if mode == "full":
            return ret
        if mode == "same":
            starts = (full_shape - s1) // 2
            return ret[tuple(slice(int(st), int(st + n)) for st, n in zip(starts, s1))]
        if mode == "valid":
            out_shape = np.abs(s1 - s2) + 1
            starts = np.minimum(s1, s2) - 1
            return ret[tuple(slice(int(st), int(st + n)) for st, n in zip(starts, out_shape))]
        raise ValueError(f"Unsupported mode: {mode!r}")


try:
    from scipy import ndimage as ndimage  # type: ignore
    from scipy import signal as signal  # type: ignore
except Exception:
    ndimage = _NDImageShim()  # type: ignore
    signal = _SignalShim()  # type: ignore

__all__ = [
    "_NDImageShim",
    "_SignalShim",
    "_struct_kernel",
    "ndimage",
    "signal",
]
