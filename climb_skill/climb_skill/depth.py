"""Depth image preprocessing and 10 Hz lag buffer matching Isaaclab_Parkour image_features.

Implemented in pure NumPy (zero PyTorch / torchvision / OpenCV dependency) so ONNX deployment
works identically in MuJoCo, desktop Python, and Jetson Python 3.8 containers.
"""
from __future__ import annotations

import numpy as np

from .contract import (
    CAMERA_FOCAL_MM,
    CAMERA_H_APERTURE_MM,
    CAMERA_OUT_H,
    CAMERA_OUT_W,
    CAMERA_RAW_H,
    CAMERA_RAW_W,
    CAMERA_V_APERTURE_MM,
    DEPTH_MAX_DIST,
)


def make_ray_scale(height: int = CAMERA_RAW_H, width: int = CAMERA_RAW_W) -> np.ndarray:
    """Factor converting planar z-depth to Euclidean distance_to_camera (IsaacLab PinholeCamera)."""
    fx = (width * CAMERA_FOCAL_MM) / CAMERA_H_APERTURE_MM
    fy = (height * CAMERA_FOCAL_MM) / CAMERA_V_APERTURE_MM
    cx = width * 0.5
    cy = height * 0.5
    v_idx, u_idx = np.meshgrid(
        np.arange(height, dtype=np.float32),
        np.arange(width, dtype=np.float32),
        indexing="ij",
    )
    return np.sqrt(1.0 + ((u_idx - cx) / fx) ** 2 + ((v_idx - cy) / fy) ** 2).astype(np.float32)


def _bicubic_aa_weight_matrix(in_size: int, out_size: int) -> np.ndarray:
    """Build 1D antialiased bicubic weight matrix matching torchvision Resize(..., BICUBIC, antialias=True)."""
    if in_size <= 0 or out_size <= 0:
        raise ValueError(f"Invalid resize dimensions: {in_size} -> {out_size}")
    scale = in_size / float(out_size)
    support = 2.0 * scale if scale > 1.0 else 2.0
    invscale = 1.0 / scale if scale > 1.0 else 1.0

    centers = (np.arange(out_size, dtype=np.float64) + 0.5) * scale
    xmin = np.maximum(np.floor(centers - support + 0.5).astype(np.int64), 0)
    xmax = np.minimum(np.floor(centers + support + 0.5).astype(np.int64), in_size)

    cols = np.arange(in_size, dtype=np.float64)[None, :]
    valid = (cols >= xmin[:, None]) & (cols < xmax[:, None])
    x = np.abs((cols + 0.5 - centers[:, None]) * invscale)

    # PIL / PyTorch antialiased bicubic kernel (Keys cubic with a = -0.5)
    a = -0.5
    w = np.where(
        x < 1.0,
        ((a + 2.0) * x - (a + 3.0)) * x * x + 1.0,
        np.where(
            x < 2.0,
            (((a * x - 5.0 * a) * x) + 8.0 * a) * x - 4.0 * a,
            0.0,
        ),
    )
    w = np.where(valid, w, 0.0)
    w_sum = np.sum(w, axis=1, keepdims=True)
    return np.divide(w, w_sum, out=np.zeros_like(w), where=w_sum != 0.0).astype(np.float32)


def bicubic_resize_aa(
    img: np.ndarray,
    out_h: int = CAMERA_OUT_H,
    out_w: int = CAMERA_OUT_W,
    _cache: dict[tuple[int, int], np.ndarray] | None = None,
) -> np.ndarray:
    """Pure-NumPy antialiased bicubic resize matching torchvision.transforms.Resize((out_h, out_w), BICUBIC)."""
    arr = np.asarray(img, dtype=np.float32)
    if arr.ndim != 2:
        raise ValueError(f"Expected 2D depth image, got shape {arr.shape}")
    in_h, in_w = arr.shape
    if in_h == out_h and in_w == out_w:
        return arr.copy()

    if _cache is None:
        wy = _bicubic_aa_weight_matrix(in_h, out_h) if in_h != out_h else None
        wx = _bicubic_aa_weight_matrix(in_w, out_w) if in_w != out_w else None
    else:
        wy = None
        if in_h != out_h:
            wy = _cache.get((in_h, out_h))
            if wy is None:
                wy = _bicubic_aa_weight_matrix(in_h, out_h)
                _cache[(in_h, out_h)] = wy
        wx = None
        if in_w != out_w:
            wx = _cache.get((in_w, out_w))
            if wx is None:
                wx = _bicubic_aa_weight_matrix(in_w, out_w)
                _cache[(in_w, out_w)] = wx

    out = arr
    if wy is not None:
        out = wy @ out
    if wx is not None:
        out = out @ wx.T
    return out.astype(np.float32)


class DepthProcessor:
    """Reproduces Isaaclab_Parkour's depth cropping, bicubic resize, normalization, and 2-frame buffer."""

    def __init__(self, max_distance: float = DEPTH_MAX_DIST, lag_frames: int = 1):
        self.max_distance = float(max_distance)
        self.lag_frames = int(lag_frames)
        self._ray_scale = make_ray_scale(CAMERA_RAW_H, CAMERA_RAW_W)
        self._resize_cache: dict[tuple[int, int], np.ndarray] = {}
        self._buffer: list[np.ndarray] = []

    def reset(self) -> None:
        self._buffer = []

    def preprocess(self, depth: np.ndarray, is_zplane: bool = True) -> np.ndarray:
        """Convert raw depth (60x106 or arbitrary HxW meters) into normalized (58, 87) float32 in [-0.5, 0.5]."""
        arr = np.asarray(depth, dtype=np.float32)
        if arr.ndim == 3:
            arr = arr.squeeze(-1)
        if is_zplane:
            if arr.shape == (CAMERA_RAW_H, CAMERA_RAW_W):
                arr = arr * self._ray_scale
            else:
                arr = arr * make_ray_scale(arr.shape[0], arr.shape[1])
        arr = np.nan_to_num(arr, nan=self.max_distance, posinf=self.max_distance, neginf=0.0)
        arr = np.clip(arr, 0.0, self.max_distance)
        # Exact IsaacLab crop: [:-2, 4:-4]
        if arr.shape[0] > 4 and arr.shape[1] > 10:
            arr = arr[:-2, 4:-4]
        resized = bicubic_resize_aa(arr, CAMERA_OUT_H, CAMERA_OUT_W, _cache=self._resize_cache)
        return (resized / self.max_distance - 0.5).astype(np.float32)

    def push_and_get(self, depth_58x87: np.ndarray) -> np.ndarray:
        """Push a processed (58, 87) frame and return the lagged frame (buffer[-2] for lag=1)."""
        frame = np.asarray(depth_58x87, dtype=np.float32).copy()
        if not self._buffer:
            self._buffer = [frame.copy() for _ in range(max(2, self.lag_frames + 1))]
        else:
            self._buffer = self._buffer[1:] + [frame]
        idx = max(0, len(self._buffer) - 1 - self.lag_frames)
        return self._buffer[idx]

    @property
    def latest(self) -> np.ndarray | None:
        if not self._buffer:
            return None
        idx = max(0, len(self._buffer) - 1 - self.lag_frames)
        return self._buffer[idx]


def overlay_depth_pip(rgb: np.ndarray, depth_norm_58x87: np.ndarray | None) -> np.ndarray:
    """Overlay normalized (58, 87) depth view into the top-right corner of an RGB video frame."""
    if depth_norm_58x87 is None:
        return rgb
    out = rgb.copy()
    d_u8 = (np.clip(depth_norm_58x87 + 0.5, 0.0, 1.0) * 255.0).astype(np.uint8)
    d_big = np.repeat(np.repeat(d_u8, 2, axis=0), 2, axis=1)
    d_rgb = np.stack([d_big, d_big, d_big], axis=-1)
    ph, pw = d_rgb.shape[:2]
    pad = 10
    y0, x0 = pad, out.shape[1] - pw - pad
    out[y0 - 2 : y0 + ph + 2, x0 - 2 : x0 + pw + 2] = 255
    out[y0 : y0 + ph, x0 : x0 + pw] = d_rgb
    return out
