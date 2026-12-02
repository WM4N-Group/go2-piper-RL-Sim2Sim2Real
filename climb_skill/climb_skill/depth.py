"""Depth image preprocessing and 10 Hz lag buffer matching Isaaclab_Parkour image_features."""
from __future__ import annotations

import numpy as np
import torch
import torchvision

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


class DepthProcessor:
    """Reproduces Isaaclab_Parkour's depth cropping, bicubic resize, normalization, and 2-frame buffer."""

    def __init__(self, max_distance: float = DEPTH_MAX_DIST, lag_frames: int = 1):
        self.max_distance = float(max_distance)
        self.lag_frames = int(lag_frames)
        self._ray_scale = make_ray_scale(CAMERA_RAW_H, CAMERA_RAW_W)
        self._resize = torchvision.transforms.Resize(
            (CAMERA_OUT_H, CAMERA_OUT_W),
            interpolation=torchvision.transforms.InterpolationMode.BICUBIC,
        )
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
        resized = self._resize(torch.from_numpy(arr)[None, ...]).squeeze(0).numpy()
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
