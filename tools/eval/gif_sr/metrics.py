"""Full-reference metrics: PSNR, SSIM, and temporal warping error."""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

from tools.eval.gif_sr.types import MetricReading

# Farneback settings shared with the product flicker filter
# (middleware/.../gif_upscale/temporal.py). The metric only measures residual;
# it does not blend frames.
_FARNEBACK = (0.5, 3, 15, 3, 5, 1.2, 0)


def as_rgb_uint8(image: np.ndarray) -> np.ndarray:
    """RGB uint8. RGBA is composited over white. Float images are 0-1 or 0-255."""
    array = np.asarray(image)
    if array.ndim == 2:
        array = np.stack([array, array, array], axis=-1)
    if array.ndim != 3 or array.shape[-1] not in (3, 4):
        raise ValueError(f"expected HxWx3 or HxWx4, got shape {array.shape}")
    if np.issubdtype(array.dtype, np.floating):
        peak = float(np.nanmax(array)) if array.size else 0.0
        scaled = array * 255.0 if peak <= 1.0 else array
        array = np.clip(np.rint(scaled), 0, 255).astype(np.uint8)
    else:
        array = np.clip(array, 0, 255).astype(np.uint8)
    if array.shape[-1] == 4:
        rgb = array[..., :3].astype(np.float32)
        alpha = array[..., 3:4].astype(np.float32) / 255.0
        array = np.clip(np.rint(rgb * alpha + 255.0 * (1.0 - alpha)), 0, 255).astype(np.uint8)
    return np.ascontiguousarray(array)


def psnr(reference: np.ndarray, restored: np.ndarray) -> float:
    """Peak signal-to-noise ratio in dB. Identical frames return infinity."""
    left = as_rgb_uint8(reference).astype(np.float64)
    right = as_rgb_uint8(restored).astype(np.float64)
    if left.shape != right.shape:
        raise ValueError(f"PSNR shape mismatch {left.shape} vs {right.shape}")
    mse = float(np.mean((left - right) ** 2))
    if mse == 0.0:
        return math.inf
    return float(10.0 * math.log10((255.0 * 255.0) / mse))


def ssim(reference: np.ndarray, restored: np.ndarray) -> float:
    """Mean structural similarity over RGB channels, data range 255."""
    from skimage.metrics import structural_similarity

    left = as_rgb_uint8(reference)
    right = as_rgb_uint8(restored)
    if left.shape != right.shape:
        raise ValueError(f"SSIM shape mismatch {left.shape} vs {right.shape}")
    side = min(left.shape[0], left.shape[1])
    window = 7 if side >= 7 else side if side % 2 == 1 else side - 1
    if window < 3:
        raise ValueError("SSIM needs an image at least 3 pixels on the short side")
    score = structural_similarity(left, right, channel_axis=-1, data_range=255, win_size=window)
    return float(score)


def temporal_warping_error(frames: Sequence[np.ndarray]) -> float:
    """Mean absolute error after warping each frame onto the next with Farneback.

    A one-frame clip has no pair, so the error is 0. The flow is backward
    (current to previous), matching the product flicker filter, and the
    residual is in 0-255 RGB units.
    """
    import cv2

    if len(frames) < 2:
        return 0.0
    rgb = [as_rgb_uint8(frame) for frame in frames]
    if any(frame.shape != rgb[0].shape for frame in rgb):
        raise ValueError("clip frames differ in shape")
    errors: list[float] = []
    pyr_scale, levels, winsize, iterations, poly_n, poly_sigma, flags = _FARNEBACK
    for previous, current in zip(rgb, rgb[1:], strict=False):
        prev_gray = cv2.cvtColor(previous, cv2.COLOR_RGB2GRAY)
        cur_gray = cv2.cvtColor(current, cv2.COLOR_RGB2GRAY)
        flow = cv2.calcOpticalFlowFarneback(
            cur_gray,
            prev_gray,
            None,
            pyr_scale,
            levels,
            winsize,
            iterations,
            poly_n,
            poly_sigma,
            flags,
        )
        warped = _warp(previous, flow)
        errors.append(float(np.mean(np.abs(warped.astype(np.float32) - current.astype(np.float32)))))
    return float(np.mean(errors))


def _warp(image: np.ndarray, flow: np.ndarray) -> np.ndarray:
    import cv2

    height, width = flow.shape[:2]
    grid_x, grid_y = np.meshgrid(np.arange(width, dtype=np.float32), np.arange(height, dtype=np.float32))
    map_x = grid_x + flow[:, :, 0]
    map_y = grid_y + flow[:, :, 1]
    return cv2.remap(
        image,
        map_x,
        map_y,
        interpolation=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_REPLICATE,
    )


def bounded_reading(name: str, value: float) -> MetricReading:
    """Store a finite score. Infinity (identical PSNR) stays available with no numeric value."""
    if math.isnan(value):
        return MetricReading(name, None, False, "score was NaN")
    if math.isinf(value):
        return MetricReading(name, None, True, "identical")
    return MetricReading(name, float(value), True, "")
