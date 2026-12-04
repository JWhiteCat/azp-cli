"""Pure cross-platform AZTD/AZMF atlas locator for AzurAssistant-compatible routes (zero Win32/macOS I/O).

Supports:
- ``AztdTerrainIndex``: reads ``*-terrain-detail.bin`` (20B header + gzip 1/6-scale DoG terrain map)
  for fast, 720p-resilient fixed-scale (2.273) minimap localization with parabolic sub-pixel refinement,
  secondary-peak margin suppression, patch contrast verification, and independent split-half checks.
- ``AzmfFeatureIndex``: lazily reads ``*-features.bin`` / ``*-landing-features.bin`` (SIFT keypoints +
  128D float32 descriptors) for local region-map registration (auto-teleport viewport panning & lost-lock
  recovery) and optional high-precision PC minimap SIFT fallback.
- ``find_local_map_player_marker``: locates the unique brown-outlined golden player arrow on an open
  region map and reads its heading via ``azp.minimap.match_arrow_orientation``.
"""
from __future__ import annotations

import gzip
import math
import os
import struct
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple, Union

import cv2
import numpy as np
from PIL import Image

from .coords import CanvasGeometry
from .minimap import estimate_player_heading, match_arrow_orientation
from .route_schema import AtlasCatalog, AtlasMap
from .vision import to_rgb_1080, to_rgb_array

ImageInput = Union[str, os.PathLike[str], Image.Image, np.ndarray]

# AzurAssistant canonical 1920x1080 minimap center & scale constants
ATLAS_MINIMAP_CX = 144
ATLAS_MINIMAP_CY = 124
AZTD_FACTOR = 6
AZTD_SIZE = 71
AZTD_SCALE = 2.273


@dataclass(frozen=True)
class SimilarityTransform:
    """2D similarity transform mapping 1920x1080 client pixels to atlas pixels."""

    a: float
    b: float
    tx: float
    ty: float
    inliers: int
    matches: int
    median_error: float
    coverage: float

    @property
    def scale(self) -> float:
        return math.hypot(self.a, self.b)

    @property
    def rotation_rad(self) -> float:
        return math.atan2(self.b, self.a)

    def project(self, x: float, y: float) -> Tuple[float, float]:
        """Map 1920x1080 screen pixel ``(x, y)`` -> atlas pixel ``(ax, ay)``."""
        return (self.a * x - self.b * y + self.tx, self.b * x + self.a * y + self.ty)

    def unproject(self, ax: float, ay: float) -> Tuple[float, float]:
        """Map atlas pixel ``(ax, ay)`` -> 1920x1080 screen pixel ``(x, y)``."""
        denom = self.a * self.a + self.b * self.b
        if denom <= 1e-12:
            return (0.0, 0.0)
        dx = ax - self.tx
        dy = ay - self.ty
        return ((self.a * dx + self.b * dy) / denom, (-self.b * dx + self.a * dy) / denom)

    def to_dict(self) -> Dict[str, object]:
        return {
            "a": round(self.a, 6),
            "b": round(self.b, 6),
            "tx": round(self.tx, 2),
            "ty": round(self.ty, 2),
            "scale": round(self.scale, 4),
            "inliers": self.inliers,
            "matches": self.matches,
            "median_error": round(self.median_error, 2),
            "coverage": round(self.coverage, 3),
        }


@dataclass(frozen=True)
class AztdPeak:
    """Correlation peak on a 1/6-scale AZTD terrain grid."""

    center_x: float
    center_y: float
    score: float
    alternative: float

    @property
    def margin(self) -> float:
        return self.score - self.alternative

    def atlas_xy(self, factor: int = AZTD_FACTOR) -> Tuple[float, float]:
        return ((self.center_x + 0.5) * factor - 0.5, (self.center_y + 0.5) * factor - 0.5)


class AztdQuery:
    """Preprocessed 71x71 north-up DoG terrain descriptor extracted from a minimap frame."""

    def __init__(self, descriptor: np.ndarray, mask: np.ndarray, used: np.ndarray) -> None:
        self.descriptor = descriptor.astype(np.float32, copy=False)
        self.mask = mask.astype(np.float32, copy=False)
        self.used = used.astype(np.bool_, copy=False)
        self.norm = float(cv2.norm(self.descriptor))
        self.pixel_count = int(self.used.sum())

    @classmethod
    def from_frame(
        cls,
        frame: ImageInput,
        *,
        geom: Optional[CanvasGeometry] = None,
        factor: int = AZTD_FACTOR,
        scale: float = AZTD_SCALE,
    ) -> "AztdQuery":
        if isinstance(frame, (str, os.PathLike)):
            with Image.open(frame) as opened:
                arr = to_rgb_array(opened)
        else:
            arr = to_rgb_array(frame)

        h, w = arr.shape[:2]
        g = geom or CanvasGeometry(width=w, height=h, rect_x=0.0, rect_y=0.0, rect_w=float(w), rect_h=float(h))
        x1, y1, x2, y2 = g.map_box(
            ATLAS_MINIMAP_CX - 92,
            ATLAS_MINIMAP_CY - 92,
            ATLAS_MINIMAP_CX + 93,
            ATLAS_MINIMAP_CY + 93,
            anchor="tl",
        )
        crop = arr[y1:y2, x1:x2]
        if crop.size == 0:
            zeros = np.zeros((AZTD_SIZE, AZTD_SIZE), dtype=np.float32)
            return cls(zeros, zeros, np.zeros((AZTD_SIZE, AZTD_SIZE), dtype=bool))
        if crop.shape[:2] != (185, 185):
            crop = np.asarray(
                Image.fromarray(crop).resize((185, 185), Image.Resampling.BILINEAR),
                dtype=np.uint8,
            )

        bgr = cv2.cvtColor(crop, cv2.COLOR_RGB2BGR)
        gray = cv2.GaussianBlur(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), (0, 0), 0.9)
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        bright = cv2.inRange(bgr, (181, 181, 181), (255, 255, 255))
        blue = cv2.inRange(hsv, (87, 113, 0), (144, 255, 255))
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
        excl_full = cv2.dilate(cv2.bitwise_or(bright, blue), kernel)
        excl_bright = cv2.dilate(bright, kernel)

        inv = factor / scale
        half = AZTD_SIZE // 2
        mat = np.array([[inv, 0.0, 92.0 - half * inv], [0.0, inv, 92.0 - half * inv]], dtype=np.float64)
        reduced = cv2.warpAffine(
            gray, mat, (AZTD_SIZE, AZTD_SIZE), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP
        ).astype(np.float32)
        excl_r = cv2.warpAffine(
            excl_full, mat, (AZTD_SIZE, AZTD_SIZE), flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP
        )

        smooth = cv2.GaussianBlur(reduced, (0, 0), 0.65)
        bg = cv2.GaussianBlur(reduced, (0, 0), 2.4)
        desc = (smooth - bg).astype(np.float32)

        yy, xx = np.ogrid[:AZTD_SIZE, :AZTD_SIZE]
        dist = np.hypot(xx - half, yy - half) * inv
        ring = (dist > 16.0) & (dist < 83.0)
        use = ring & (excl_r == 0)
        if int(use.sum()) < int(ring.sum() * 0.20):
            excl_b = cv2.warpAffine(
                excl_bright, mat, (AZTD_SIZE, AZTD_SIZE), flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP
            )
            use = ring & (excl_b == 0)

        mask = use.astype(np.float32)
        desc = np.where(use, desc, 0.0).astype(np.float32)
        return cls(desc, mask, use)

    def half_split(self, divide_x: bool, positive: bool, gap: int = 5) -> "AztdQuery":
        half = AZTD_SIZE // 2
        yy, xx = np.ogrid[:AZTD_SIZE, :AZTD_SIZE]
        axis = (xx - half) if divide_x else (yy - half)
        keep = self.used & ((axis >= gap) if positive else (axis < -gap))
        mask = keep.astype(np.float32)
        desc = np.where(keep, self.descriptor, 0.0).astype(np.float32)
        return AztdQuery(desc, mask, keep)


def _parabolic_offset(left: float, center: float, right: float) -> float:
    denom = left - 2.0 * center + right
    if denom >= -1e-8 or not (math.isfinite(left) and math.isfinite(right) and math.isfinite(center)):
        return 0.0
    return max(-0.5, min(0.5, 0.5 * (left - right) / denom))


class AztdTerrainIndex:
    """Loads an ``AZTD`` v1 binary terrain-detail index for fast DoG minimap localization."""

    def __init__(self, path: str, width: int, height: int) -> None:
        with open(path, "rb") as f:
            header = f.read(20)
            if len(header) < 20 or header[:4] != b"AZTD":
                raise ValueError(f"Invalid AZTD header: {path}")
            version, cols, rows, factor = struct.unpack("<iiii", header[4:20])
            if version != 1 or factor <= 0:
                raise ValueError(f"Unsupported AZTD version={version} factor={factor}: {path}")
            if cols != round(width / factor) or rows != round(height / factor):
                raise ValueError(f"AZTD dimensions ({cols}x{rows}) do not match map ({width}x{height} / {factor}).")
            payload = gzip.decompress(f.read())
        if len(payload) != rows * cols:
            raise ValueError(f"AZTD decompressed size mismatch: {len(payload)} != {rows * cols}")

        raw = np.frombuffer(payload, dtype=np.uint8).reshape(rows, cols)
        self.factor = factor
        self.width = width
        self.height = height
        self.terrain = raw.astype(np.float32) * 0.25 - 32.0
        self.energy = self.terrain * self.terrain

    def search(
        self,
        query: AztdQuery,
        *,
        near: Optional[Tuple[float, float]] = None,
        radius: float = 0.0,
        exclude_bins: int = 7,
    ) -> AztdPeak:
        if query.norm < 10.0 or query.pixel_count < 80:
            return AztdPeak(0.0, 0.0, -1.0, -1.0)

        rows, cols = self.terrain.shape
        x0, y0, x1, y1 = 0, 0, cols, rows
        if near is not None and radius > 0.0:
            nx = (near[0] + 0.5) / self.factor - 0.5
            ny = (near[1] + 0.5) / self.factor - 0.5
            pad = AZTD_SIZE // 2 + int(math.ceil(radius / self.factor))
            x0 = max(0, int(math.floor(nx)) - pad)
            y0 = max(0, int(math.floor(ny)) - pad)
            x1 = min(cols, int(math.ceil(nx)) + pad + 1)
            y1 = min(rows, int(math.ceil(ny)) + pad + 1)
            if (x1 - x0) < AZTD_SIZE or (y1 - y0) < AZTD_SIZE:
                return AztdPeak(0.0, 0.0, -1.0, -1.0)

        sub_t = self.terrain[y0:y1, x0:x1]
        sub_e = self.energy[y0:y1, x0:x1]
        scores = cv2.matchTemplate(sub_t, query.descriptor, cv2.TM_CCORR)
        enorm = cv2.matchTemplate(sub_e, query.mask, cv2.TM_CCORR)
        min_energy = max(1.0, float(query.pixel_count) * 0.25)
        enorm = np.sqrt(np.maximum(enorm, min_energy))
        scores = np.clip(scores / (enorm * query.norm), -1.0, 1.0)

        _, best, _, at = cv2.minMaxLoc(scores)
        px, py = int(at[0]), int(at[1])
        dx = 0.0
        dy = 0.0
        sh, sw = scores.shape
        if 0 < px < sw - 1:
            dx = _parabolic_offset(float(scores[py, px - 1]), float(best), float(scores[py, px + 1]))
        if 0 < py < sh - 1:
            dy = _parabolic_offset(float(scores[py - 1, px]), float(best), float(scores[py + 1, px]))

        exc = min(exclude_bins, max(2, min(sh, sw) // 3))
        alt_map = scores.copy()
        alt_map[max(0, py - exc) : min(sh, py + exc + 1), max(0, px - exc) : min(sw, px + exc + 1)] = -2.0
        valid_alt = alt_map > -1.5
        other = float(alt_map[valid_alt].max()) if np.any(valid_alt) else 0.0
        return AztdPeak(
            center_x=float(x0 + px + dx + AZTD_SIZE // 2),
            center_y=float(y0 + py + dy + AZTD_SIZE // 2),
            score=float(best),
            alternative=other,
        )

    def verify_patches(
        self,
        query: AztdQuery,
        peak: AztdPeak,
        *,
        trim_occlusion: bool = False,
    ) -> Tuple[bool, int, int, float]:
        """Sub-patch contrast correlation check across 9x9 tiles inside the 71x71 disk."""
        window = cv2.getRectSubPix(self.terrain, (AZTD_SIZE, AZTD_SIZE), (peak.center_x, peak.center_y))
        tested = 0
        passed = 0
        quadrants = set()
        centers: List[Tuple[int, int]] = []
        half = AZTD_SIZE // 2
        req_corr = 0.72 if trim_occlusion else 0.60

        for y in range(3, AZTD_SIZE - 9, 9):
            for x in range(3, AZTD_SIZE - 9, 9):
                u = query.used[y : y + 9, x : x + 9]
                cnt = int(u.sum())
                if cnt < 28:
                    continue
                a = window[y : y + 9, x : x + 9][u].astype(np.float64)
                b = query.descriptor[y : y + 9, x : x + 9][u].astype(np.float64)
                a0 = a - a.mean()
                b0 = b - b.mean()
                ea = float(np.dot(a0, a0))
                eb = float(np.dot(b0, b0))
                if min(ea, eb) < 1.5 * cnt:
                    continue
                tested += 1
                cross = float(np.dot(a0, b0))
                if cross <= 0.0:
                    continue
                if trim_occlusion:
                    gain = cross / ea
                    errs = np.abs(b0 - gain * a0)
                    keep_n = max(20, int(math.ceil(cnt * 0.85)))
                    idx = np.argpartition(errs, keep_n - 1)[:keep_n]
                    a0 = a[idx] - a[idx].mean()
                    b0 = b[idx] - b[idx].mean()
                    ea = float(np.dot(a0, a0))
                    eb = float(np.dot(b0, b0))
                    cross = float(np.dot(a0, b0))
                    if min(ea, eb) < keep_n or cross <= 0.0:
                        continue
                corr = cross / math.sqrt(ea * eb)
                if corr >= req_corr:
                    passed += 1
                    centers.append((x + 4, y + 4))
                    quadrants.add((x + 4 > half, y + 4 > half))

        if passed < 12 or tested == 0 or passed < 0.55 * tested or len(quadrants) < 3:
            return False, passed, tested, 0.0
        span_x = max(p[0] for p in centers) - min(p[0] for p in centers)
        span_y = max(p[1] for p in centers) - min(p[1] for p in centers)
        span = min(span_x, span_y) / float(AZTD_SIZE)
        return span >= 0.35, passed, tested, span

    def verify_split_halves(
        self,
        query: AztdQuery,
        peak: AztdPeak,
        *,
        near: Optional[Tuple[float, float]] = None,
        radius: float = 0.0,
        max_err_atlas: float = 8.0,
    ) -> Tuple[bool, Optional[float]]:
        """Check whether two disjoint opposite halves independently agree on ``peak``."""
        best_err: Optional[float] = None
        for divide_x in (True, False):
            h1 = query.half_split(divide_x, False, gap=5)
            h2 = query.half_split(divide_x, True, gap=5)
            if h1.norm < 12.0 or h2.norm < 12.0 or h1.pixel_count < 160 or h2.pixel_count < 160:
                continue
            p1 = self.search(h1, near=near, radius=radius, exclude_bins=5)
            p2 = self.search(h2, near=near, radius=radius, exclude_bins=5)
            e1 = self.factor * math.hypot(p1.center_x - peak.center_x, p1.center_y - peak.center_y)
            e2 = self.factor * math.hypot(p2.center_x - peak.center_x, p2.center_y - peak.center_y)
            mean_e = 0.5 * (e1 + e2)
            if best_err is None or mean_e < best_err:
                best_err = mean_e
            if (
                p1.score >= 0.45
                and p2.score >= 0.45
                and p1.margin >= 0.08
                and p2.margin >= 0.08
                and e1 <= max_err_atlas
                and e2 <= max_err_atlas
            ):
                return True, mean_e
        return False, best_err


class AzmfFeatureIndex:
    """Lazy reader for ``AZMF`` v1 SIFT feature indexes (local map registration & SIFT fallback)."""

    def __init__(self, path: str, width: int, height: int) -> None:
        with open(path, "rb") as f:
            header = f.read(20)
            if len(header) < 20 or header[:4] != b"AZMF":
                raise ValueError(f"Invalid AZMF header: {path}")
            version, count, ref_factor = struct.unpack("<iid", header[4:20])
            if version != 1 or not (100 <= count <= 500000) or not (1.0 <= ref_factor <= 4.0):
                raise ValueError(f"Invalid AZMF metadata: version={version}, count={count}, factor={ref_factor}")
            pts_raw = f.read(count * 8)
            desc_raw = f.read(count * 128 * 4)
        if len(pts_raw) != count * 8 or len(desc_raw) != count * 512:
            raise ValueError(f"Truncated AZMF file: {path}")

        self.width = width
        self.height = height
        self.reference_factor = float(ref_factor)
        self.keypoints = np.frombuffer(pts_raw, dtype=np.float32).reshape(count, 2).copy()
        self.descriptors = np.frombuffer(desc_raw, dtype=np.float32).reshape(count, 128).copy()
        self._bf = cv2.BFMatcher(cv2.NORM_L2)
        self._flann: Optional[cv2.FlannBasedMatcher] = None

    def _get_flann(self) -> cv2.FlannBasedMatcher:
        if self._flann is None:
            flann = cv2.FlannBasedMatcher({"algorithm": 1, "trees": 4}, {"checks": 96})
            flann.add([self.descriptors])
            flann.train()
            self._flann = flann
        return self._flann

    def _match_query(
        self,
        q_pts: np.ndarray,
        q_desc: np.ndarray,
        region: Tuple[int, int, int, int],
        resize: float,
        q_w: int,
        q_h: int,
        *,
        circular: bool,
        min_inliers: int,
        near: Optional[Tuple[float, float]] = None,
        radius: float = 650.0,
        descriptor_ratio: float = 0.72,
        min_inlier_ratio: float = 0.58,
    ) -> Optional[SimilarityTransform]:
        if q_desc is None or len(q_desc) < min_inliers:
            return None

        local_idx: Optional[np.ndarray] = None
        if near is not None and radius > 0.0:
            ax = self.keypoints[:, 0] * self.reference_factor
            ay = self.keypoints[:, 1] * self.reference_factor
            sel = (np.abs(ax - near[0]) < radius) & (np.abs(ay - near[1]) < radius)
            local_idx = np.flatnonzero(sel)
            if len(local_idx) < min_inliers:
                return None
            pairs = self._bf.knnMatch(q_desc, self.descriptors[local_idx], k=2)
        else:
            pairs = self._get_flann().knnMatch(q_desc, k=2)

        best_by_train: Dict[int, Tuple[int, float]] = {}
        for pair in pairs:
            if len(pair) != 2:
                continue
            m0, m1 = pair[0], pair[1]
            if m0.distance < descriptor_ratio * m1.distance:
                prev = best_by_train.get(m0.trainIdx)
                if prev is None or m0.distance < prev[1]:
                    best_by_train[m0.trainIdx] = (m0.queryIdx, m0.distance)

        if len(best_by_train) < min_inliers:
            return None

        train_ids = list(best_by_train.keys())
        src = np.array([q_pts[best_by_train[t][0]] for t in train_ids], dtype=np.float32)
        if local_idx is not None:
            dst = np.array([self.keypoints[local_idx[t]] for t in train_ids], dtype=np.float32)
        else:
            dst = np.array([self.keypoints[t] for t in train_ids], dtype=np.float32)

        affine, inliers = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=3.0)
        if affine is None or inliers is None:
            return None

        inlier_idx = np.flatnonzero(inliers.ravel() != 0)
        n_inliers = int(len(inlier_idx))
        n_matches = len(train_ids)
        if n_inliers < min_inliers or n_inliers < n_matches * min_inlier_ratio:
            return None

        in_src = src[inlier_idx]
        in_dst = dst[inlier_idx]
        span_x = float(in_src[:, 0].max() - in_src[:, 0].min())
        span_y = float(in_src[:, 1].max() - in_src[:, 1].min())
        coverage = min(span_x / max(1.0, float(q_w)), span_y / max(1.0, float(q_h)))
        if coverage < (0.28 if circular else 0.30):
            return None

        cells = {
            (min(2, int(p[0] * 3 / max(1, q_w))), min(2, int(p[1] * 3 / max(1, q_h))))
            for p in in_src
        }
        if len(cells) < 3:
            return None

        a = float(affine[0, 0])
        b = float(affine[1, 0])
        tx = float(affine[0, 2])
        ty = float(affine[1, 2])
        pred_x = a * in_src[:, 0] - b * in_src[:, 1] + tx
        pred_y = b * in_src[:, 0] + a * in_src[:, 1] + ty
        errs = np.hypot(pred_x - in_dst[:, 0], pred_y - in_dst[:, 1])
        med_err = float(np.median(errs))
        if med_err > 2.0:
            return None

        # Restore transform to full 1920x1080 client pixels -> atlas pixels
        rx, ry, _, _ = region
        off = (resize - 1.0) / 2.0
        tx += a * (off - resize * rx) - b * (off - resize * ry)
        ty += b * (off - resize * rx) + a * (off - resize * ry)
        rf = self.reference_factor
        return SimilarityTransform(
            a=a * resize * rf,
            b=b * resize * rf,
            tx=tx * rf + (rf - 1.0) / 2.0,
            ty=ty * rf + (rf - 1.0) / 2.0,
            inliers=n_inliers,
            matches=n_matches,
            median_error=med_err * rf,
            coverage=coverage,
        )

    def match_local_map(
        self,
        frame: ImageInput,
        *,
        local_map_scale: float,
        excluded_center: Optional[Tuple[float, float]] = None,
        excluded_radius: int = 75,
        min_inliers: int = 35,
        allow_zoom: bool = True,
    ) -> Optional[SimilarityTransform]:
        iso, _ = _to_isotropic_reference(frame)
        ih, iw = iso.shape[:2]
        rx, ry = 80, 100
        rw = min(1300, max(120, iw - rx - 100))
        rh = min(825, max(120, ih - ry - 100))
        resize = 0.35
        crop = iso[ry : ry + rh, rx : rx + rw]
        gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
        query = cv2.resize(gray, (0, 0), fx=resize, fy=resize, interpolation=cv2.INTER_AREA)
        mask = np.full(query.shape, 255, dtype=np.uint8)
        if excluded_center is not None and excluded_radius > 0:
            ex = int(round((excluded_center[0] - rx) * resize))
            ey = int(round((excluded_center[1] - ry) * resize))
            cv2.circle(mask, (ex, ey), int(math.ceil(excluded_radius * resize)), 0, -1)

        sift = cv2.SIFT_create(nfeatures=12000, nOctaveLayers=3, contrastThreshold=0.02)
        kps, desc = sift.detectAndCompute(query, mask)
        if not kps or desc is None or len(kps) < min_inliers:
            return None
        pts = np.array([kp.pt for kp in kps], dtype=np.float32)
        tf = self._match_query(
            pts,
            desc,
            (rx, ry, rw, rh),
            resize,
            query.shape[1],
            query.shape[0],
            circular=False,
            min_inliers=min_inliers,
        )
        if tf is None:
            return None
        if abs(tf.rotation_rad) > 0.05:
            return None
        ratio = tf.scale / local_map_scale
        if allow_zoom:
            if not (0.45 <= ratio <= 2.40):
                return None
        elif not (0.85 <= ratio <= 1.15):
            return None
        return tf

    def match_minimap(
        self,
        frame: ImageInput,
        *,
        near: Optional[Tuple[float, float]] = None,
        radius: float = 450.0,
        min_inliers: int = 14,
    ) -> Optional[SimilarityTransform]:
        arr = to_rgb_1080(frame)
        rx, ry, rw, rh = 64, 45, 160, 160
        crop = arr[ry : ry + rh, rx : rx + rw]
        gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
        mask = np.zeros(gray.shape, dtype=np.uint8)
        cv2.circle(mask, (rw // 2, rh // 2 - 1), 67, 255, -1)
        cv2.circle(mask, (rw // 2, rh // 2 - 1), 14, 0, -1)

        sift = cv2.SIFT_create(nfeatures=6000, nOctaveLayers=3, contrastThreshold=0.02)
        kps, desc = sift.detectAndCompute(gray, mask)
        if not kps or desc is None or len(kps) < min_inliers:
            return None
        pts = np.array([kp.pt for kp in kps], dtype=np.float32)
        tf = self._match_query(
            pts,
            desc,
            (rx, ry, rw, rh),
            1.0,
            rw,
            rh,
            circular=True,
            min_inliers=min_inliers,
            near=near,
            radius=radius,
        )
        if tf is None:
            return None
        if abs(tf.rotation_rad) > 0.04 or not (2.05 <= tf.scale <= 2.52):
            return None
        return tf


def _to_isotropic_reference(frame: ImageInput) -> Tuple[np.ndarray, float]:
    """Rescale any viewport isotropically by ``1 / ui_scale`` so 16:9 stays 1920x1080 without distortion."""
    if isinstance(frame, (str, os.PathLike)):
        with Image.open(frame) as opened:
            arr = to_rgb_array(opened)
    else:
        arr = to_rgb_array(frame)
    h, w = arr.shape[:2]
    geom = CanvasGeometry(width=w, height=h, rect_x=0.0, rect_y=0.0, rect_w=float(w), rect_h=float(h))
    ui_scale = geom.ui_scale
    if abs(ui_scale - 1.0) < 1e-4:
        return arr, 1.0
    iso_w = max(1, int(round(w / ui_scale)))
    iso_h = max(1, int(round(h / ui_scale)))
    interp = cv2.INTER_AREA if ui_scale > 1.0 else cv2.INTER_LINEAR
    return cv2.resize(arr, (iso_w, iso_h), interpolation=interp), ui_scale


def find_local_map_player_marker(frame: ImageInput) -> Optional[Tuple[float, float, Optional[float]]]:
    """Locate the unique player arrow on an open region map (in isotropic 1080p-scale coordinates).

    Uses the opaque brown outline + golden interior color signatures (resistant to the pulsing orange
    halo) and ``match_arrow_orientation`` to verify arrow shape and extract heading.
    Returns ``(screen_x, screen_y, facing_deg)`` or ``None`` if absent or ambiguous.
    """
    arr, _ = _to_isotropic_reference(frame)
    ih, iw = arr.shape[:2]
    ox, oy = 30, 95
    ow = max(64, iw - ox - 140)
    oh = max(64, ih - oy - 130)
    sub = arr[oy : oy + oh, ox : ox + ow].astype(np.int16)
    r, g, b = sub[:, :, 0], sub[:, :, 1], sub[:, :, 2]

    brown = (
        (r >= 100)
        & (r <= 220)
        & (g >= 65)
        & (g <= 180)
        & (b <= 145)
        & ((r - g) >= 20)
        & ((r - g) <= 90)
        & ((g - b) >= 15)
        & ((g - b) <= 80)
    )
    gold = (r >= 220) & (g >= 145) & ((r - g) >= 5) & ((g - b) >= 55)

    contours, _ = cv2.findContours((brown.astype(np.uint8) * 255), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    candidates: List[Tuple[float, float, Optional[float]]] = []
    for cnt in contours:
        area = cv2.contourArea(cnt)
        if not (45.0 <= area <= 1100.0):
            continue
        bx, by, bw, bh = cv2.boundingRect(cnt)
        if not (13 <= bw <= 48 and 13 <= bh <= 48):
            continue
        cx = bx + bw // 2
        cy = by + bh // 2
        x0, y0 = cx - 24, cy - 24
        if x0 < 0 or y0 < 0 or x0 + 49 > ow or y0 + 49 > oh:
            continue
        # Combine brown outline and gold interior into solid arrow silhouette
        patch_gold = gold[y0 : y0 + 49, x0 : x0 + 49]
        if int(patch_gold.sum()) < 25:
            continue
        patch_shape = brown[y0 : y0 + 49, x0 : x0 + 49] | patch_gold
        # Keep the connected component closest to patch center (24, 24)
        n_lbl, labels = cv2.connectedComponents(patch_shape.astype(np.uint8))
        best_lbl = 0
        best_d2 = 1e9
        for lid in range(1, n_lbl):
            ly, lx = np.where(labels == lid)
            if len(lx) < 25:
                continue
            d2 = float((lx.mean() - 24.0) ** 2 + (ly.mean() - 24.0) ** 2)
            if d2 < best_d2:
                best_d2 = d2
                best_lbl = lid
        if best_lbl == 0 or best_d2 > 64.0:
            continue
        comp = labels == best_lbl
        # Fill interior holes via convex/external contour so hollow outlines become solid silhouettes
        sub_cnts, _ = cv2.findContours((comp.astype(np.uint8) * 255), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not sub_cnts:
            continue
        filled = np.zeros_like(comp, dtype=np.uint8)
        cv2.drawContours(filled, [max(sub_cnts, key=cv2.contourArea)], 0, 255, -1)
        # Scale down slightly if larger than minimap arrow so match_arrow_orientation accepts it cleanly
        filled_bool = filled > 0
        if int(filled_bool.sum()) > 175:
            small = cv2.resize(filled, (25, 25), interpolation=cv2.INTER_NEAREST) > 0
            deg, iou, margin = match_arrow_orientation(small, min_iou=0.60, min_margin=0.04)
        else:
            deg, iou, margin = match_arrow_orientation(filled_bool, min_iou=0.60, min_margin=0.04)
        if deg is None:
            continue
        # Refine center to centroid of filled silhouette
        fy, fx = np.where(filled_bool)
        sx = float(ox + x0 + fx.mean())
        sy = float(oy + y0 + fy.mean())
        if not any(abs(c[0] - sx) <= 6.0 and abs(c[1] - sy) <= 6.0 for c in candidates):
            candidates.append((sx, sy, round(deg % 360.0, 1)))

    if len(candidates) != 1:
        return None
    return candidates[0]


def ground_anchor(atlas_x: float, atlas_y: float, scale: float, facing_deg: Optional[float]) -> Tuple[float, float]:
    """Adjust local-map arrow center to character ground point (ported from NavigationRecognizer.GroundAnchor)."""
    if facing_deg is None or not math.isfinite(facing_deg):
        return (atlas_x, atlas_y)
    rad = math.radians(facing_deg)
    sin_a, cos_a = math.sin(rad), math.cos(rad)
    forward, right = 2.9, -0.75
    return (
        atlas_x - 0.5 + scale * (forward * sin_a + right * cos_a),
        atlas_y + 2.8 + scale * (-forward * cos_a + right * sin_a),
    )


class RouteAtlasLocator:
    """Unified multi-region locator backed by AZTD terrain indexes and lazy AZMF SIFT indexes."""

    def __init__(self, catalog: AtlasCatalog) -> None:
        self.catalog = catalog
        self._aztd: Dict[str, AztdTerrainIndex] = {}
        self._azmf: Dict[str, AzmfFeatureIndex] = {}

    def get_aztd(self, map_id: str) -> Optional[AztdTerrainIndex]:
        if map_id in self._aztd:
            return self._aztd[map_id]
        amap = self.catalog.get_map(map_id)
        if amap is None or not amap.terrain_detail_file:
            return None
        path = self.catalog.resolve_file(amap.terrain_detail_file)
        if not os.path.isfile(path):
            return None
        idx = AztdTerrainIndex(path, amap.width, amap.height)
        self._aztd[map_id] = idx
        return idx

    def get_azmf(self, map_id: str) -> Optional[AzmfFeatureIndex]:
        if map_id in self._azmf:
            return self._azmf[map_id]
        amap = self.catalog.get_map(map_id)
        if amap is None or not amap.feature_file:
            return None
        path = self.catalog.resolve_file(amap.feature_file)
        if not os.path.isfile(path):
            return None
        idx = AzmfFeatureIndex(path, amap.width, amap.height)
        self._azmf[map_id] = idx
        return idx

    def locate_minimap(
        self,
        frame: ImageInput,
        *,
        map_id: Optional[str] = None,
        hint_xy: Optional[Tuple[float, float]] = None,
        search_radius: float = 0.0,
        allow_sift: bool = False,
        min_score: float = 0.52,
        min_margin: float = 0.12,
    ) -> Dict[str, object]:
        """Locate player ``(map_id, x, y, facing_deg)`` in atlas coordinates from a world-HUD frame."""
        if isinstance(frame, (str, os.PathLike)):
            with Image.open(frame) as opened:
                rgb_arr = to_rgb_array(opened)
        else:
            rgb_arr = to_rgb_array(frame)

        h, w = rgb_arr.shape[:2]
        geom = CanvasGeometry(width=w, height=h, rect_x=0.0, rect_y=0.0, rect_w=float(w), rect_h=float(h))
        facing = estimate_player_heading(rgb_arr, geom=geom)
        query = AztdQuery.from_frame(rgb_arr, geom=geom)

        target_maps: List[AtlasMap] = (
            [m for m in self.catalog.maps if m.id == map_id] if map_id else list(self.catalog.maps)
        )
        peaks: List[Tuple[AtlasMap, AztdTerrainIndex, AztdPeak]] = []
        if query.norm >= 10.0:
            for amap in target_maps:
                idx = self.get_aztd(amap.id)
                if idx is None:
                    continue
                use_near = hint_xy if (hint_xy is not None and (map_id == amap.id or len(target_maps) == 1)) else None
                pk = idx.search(query, near=use_near, radius=search_radius if use_near is not None else 0.0)
                peaks.append((amap, idx, pk))

        peaks.sort(key=lambda item: item[2].score, reverse=True)
        if peaks:
            best_map, best_idx, peak = peaks[0]
            other_map_score = peaks[1][2].score if len(peaks) > 1 else 0.0
            eff_alt = max(peak.alternative, other_map_score)
            eff_margin = peak.score - eff_alt
            ax, ay = peak.atlas_xy(best_idx.factor)

            verified = False
            verify_detail = ""
            use_near = hint_xy if (hint_xy is not None and (map_id == best_map.id or len(target_maps) == 1)) else None
            if peak.score >= min_score and eff_margin >= min_margin:
                p_ok, p_pass, p_tot, _ = best_idx.verify_patches(query, peak, trim_occlusion=False)
                if p_ok:
                    verified = True
                    verify_detail = f"patches:{p_pass}/{p_tot}"
                else:
                    h_ok, h_err = best_idx.verify_split_halves(
                        query,
                        peak,
                        near=use_near,
                        radius=search_radius if use_near is not None else 0.0,
                    )
                    if h_ok:
                        verified = True
                        verify_detail = f"halves:{h_err:.1f}px"
                    elif peak.score >= 0.66 and eff_margin >= 0.22:
                        p2_ok, p2_pass, p2_tot, _ = best_idx.verify_patches(query, peak, trim_occlusion=True)
                        if p2_ok:
                            verified = True
                            verify_detail = f"patches_trim:{p2_pass}/{p2_tot}"
            elif use_near is not None and peak.score >= 0.42 and eff_margin >= 0.18:
                # Continuity-constrained local tracking over sparse grass / icon-occluded minimaps
                p_ok, p_pass, p_tot, _ = best_idx.verify_patches(query, peak, trim_occlusion=False)
                if p_ok or (p_tot > 0 and p_pass >= 8):
                    verified = True
                    verify_detail = f"local_patches:{p_pass}/{p_tot}"
                else:
                    h_ok, h_err = best_idx.verify_split_halves(
                        query,
                        peak,
                        near=use_near,
                        radius=search_radius,
                    )
                    if h_ok or (h_err is not None and h_err <= 4.0):
                        verified = True
                        verify_detail = f"local_halves:{h_err:.1f}px"

            if verified and best_map.contains_xy(ax, ay):
                return {
                    "ok": True,
                    "method": "aztd",
                    "map_id": best_map.id,
                    "map_name": best_map.name,
                    "floor": best_map.floor,
                    "coordinate_version": best_map.coordinate_version,
                    "x": round(ax, 2),
                    "y": round(ay, 2),
                    "facing_deg": facing,
                    "confidence": round(peak.score, 3),
                    "second_best": round(eff_alt, 3),
                    "peak_margin": round(eff_margin, 3),
                    "verify": verify_detail,
                }

        # Optional SIFT fallback when AZTD cannot verify (e.g. sparse terrain on PC 1080p)
        if allow_sift:
            sift_hits: List[Tuple[AtlasMap, SimilarityTransform]] = []
            for amap in target_maps:
                fidx = self.get_azmf(amap.id)
                if fidx is None:
                    continue
                use_near = hint_xy if (hint_xy is not None and map_id == amap.id) else None
                tf = fidx.match_minimap(
                    rgb_arr,
                    near=use_near,
                    radius=max(250.0, search_radius) if use_near is not None else 450.0,
                )
                if tf is not None:
                    sift_hits.append((amap, tf))
            sift_hits.sort(key=lambda item: item[1].inliers, reverse=True)
            if sift_hits and (len(sift_hits) == 1 or sift_hits[0][1].inliers >= sift_hits[1][1].inliers * 1.5):
                amap, tf = sift_hits[0]
                ax, ay = tf.project(ATLAS_MINIMAP_CX, ATLAS_MINIMAP_CY)
                if amap.contains_xy(ax, ay):
                    return {
                        "ok": True,
                        "method": "azmf",
                        "map_id": amap.id,
                        "map_name": amap.name,
                        "floor": amap.floor,
                        "coordinate_version": amap.coordinate_version,
                        "x": round(ax, 2),
                        "y": round(ay, 2),
                        "facing_deg": facing,
                        "confidence": round(tf.inliers / max(1.0, float(tf.matches)), 3),
                        "inliers": tf.inliers,
                        "matches": tf.matches,
                        "median_error": round(tf.median_error, 2),
                    }

        diag: Dict[str, object] = {
            "ok": False,
            "error": "minimap_localization_failed",
            "facing_deg": facing,
        }
        if peaks:
            best_map, _, peak = peaks[0]
            other_map_score = peaks[1][2].score if len(peaks) > 1 else 0.0
            eff_alt = max(peak.alternative, other_map_score)
            diag.update(
                {
                    "best_map_id": best_map.id,
                    "confidence": round(peak.score, 3),
                    "second_best": round(eff_alt, 3),
                    "peak_margin": round(peak.score - eff_alt, 3),
                }
            )
        return diag

    def locate_local_map(
        self,
        frame: ImageInput,
        *,
        map_id: Optional[str] = None,
        detect_player: bool = True,
    ) -> Dict[str, object]:
        """Register an open region map via AZMF SIFT and optionally locate the player marker."""
        iso, ui_scale = _to_isotropic_reference(frame)
        marker = find_local_map_player_marker(iso) if detect_player else None
        excl_center = (marker[0], marker[1]) if marker is not None else None

        target_maps = [m for m in self.catalog.maps if m.id == map_id] if map_id else list(self.catalog.maps)
        hits: List[Tuple[AtlasMap, SimilarityTransform]] = []
        for amap in target_maps:
            fidx = self.get_azmf(amap.id)
            if fidx is None:
                continue
            tf = fidx.match_local_map(
                iso,
                local_map_scale=amap.local_map_scale,
                excluded_center=excl_center,
            )
            if tf is not None:
                hits.append((amap, tf))

        hits.sort(key=lambda item: item[1].inliers, reverse=True)
        if not hits or (len(hits) > 1 and hits[0][1].inliers < hits[1][1].inliers * 1.5):
            return {
                "ok": False,
                "error": "local_map_registration_failed",
                "player_screen": [round(marker[0], 1), round(marker[1], 1)] if marker else None,
            }

        amap, tf = hits[0]
        out: Dict[str, object] = {
            "ok": True,
            "method": "azmf_local_map",
            "map_id": amap.id,
            "map_name": amap.name,
            "floor": amap.floor,
            "coordinate_version": amap.coordinate_version,
            "ui_scale": round(ui_scale, 4),
            "transform": tf,
            "registration": tf.to_dict(),
            "player_screen": None,
            "x": None,
            "y": None,
            "facing_deg": None,
        }
        if marker is not None:
            sx, sy, img_deg = marker
            facing = ((img_deg + math.degrees(tf.rotation_rad)) % 360.0) if img_deg is not None else None
            px, py = tf.project(sx, sy)
            gx, gy = ground_anchor(px, py, tf.scale, facing)
            if amap.contains_xy(gx, gy):
                out["player_screen"] = [round(sx, 1), round(sy, 1)]
                out["x"] = round(gx, 2)
                out["y"] = round(gy, 2)
                out["facing_deg"] = round(facing, 1) if facing is not None else None
        return out


__all__ = [
    "ATLAS_MINIMAP_CX",
    "ATLAS_MINIMAP_CY",
    "AZTD_FACTOR",
    "AZTD_SCALE",
    "AZTD_SIZE",
    "AzmfFeatureIndex",
    "AztdPeak",
    "AztdQuery",
    "AztdTerrainIndex",
    "RouteAtlasLocator",
    "SimilarityTransform",
    "find_local_map_player_marker",
    "ground_anchor",
]
