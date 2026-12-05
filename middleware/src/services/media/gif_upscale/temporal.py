"""Flow-guided flicker reduction, a post-pass after any per-frame scaler (G3-D, #1142).

Farneback flow runs on the *source* frames: a per-frame model invents detail
independently each frame, so flow measured on its output would track the flicker
it should remove. The flow is scaled to output size, the previous (already
smoothed) output is warped onto the current frame, and RGB is blended in where
the source warp error says the motion estimate holds. Alpha is never touched.

``flow_anime`` copies the previous output for held source frames (anime animates
on twos and threes, so a held cel must not shimmer) and blends more gently elsewhere,
because flat cels with hard lines ghost sooner than photo texture.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np

from middleware.src.services.media.gif_upscale.base import AlgorithmError

MODES = ("off", "flow", "flow_anime")
_BLEND = {"flow": 0.5, "flow_anime": 0.3}
# Source warp error (0..1 RGB+alpha mean) at which confidence reaches zero.
_ERROR_CUTOFF = 0.08
# Max per-channel source change, on 0..255, that still counts as a held frame.
_HELD_TOLERANCE = 2


def temporal_mode(params: dict[str, Any]) -> str:
    """``params["temporal"]`` normalized; an unknown name raises."""
    mode = str(params.get("temporal") or "off").strip().lower()
    if mode not in MODES:
        raise AlgorithmError(f"Unknown temporal mode {mode!r}; use off, flow or flow_anime.")
    if mode != "off":
        _cv2()
    return mode


def _cv2() -> Any:
    try:
        import cv2
    except ImportError as exc:
        raise AlgorithmError(f"Temporal flicker reduction needs opencv (cv2): {exc}") from exc
    return cv2


def _as_unit(frame: np.ndarray) -> np.ndarray:
    array = np.asarray(frame)
    if array.dtype == np.uint8:
        return array.astype(np.float32) / 255.0
    return array.astype(np.float32, copy=False)


def _like(result: np.ndarray, reference: np.ndarray) -> np.ndarray:
    if np.asarray(reference).dtype == np.uint8:
        return np.clip(np.rint(result * 255.0), 0, 255).astype(np.uint8)
    return result.astype(np.asarray(reference).dtype, copy=False)


def _gray(cv2: Any, source: np.ndarray) -> np.ndarray:
    rgb = np.clip(np.rint(source[:, :, :3] * 255.0), 0, 255).astype(np.uint8)
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)


class FlickerFilter:
    """Stateful per-clip filter; feed frames in display order. Not thread-safe."""

    def __init__(self, mode: str) -> None:
        if mode not in MODES:
            raise AlgorithmError(f"Unknown temporal mode {mode!r}; use off, flow or flow_anime.")
        self.mode = mode
        self._cv2 = _cv2() if mode != "off" else None
        self._prev_src: np.ndarray | None = None
        self._prev_gray: np.ndarray | None = None
        self._prev_out: np.ndarray | None = None

    def step(self, source: np.ndarray, output: np.ndarray) -> np.ndarray:
        """Return the smoothed ``output``, same dtype. ``source`` is the frame it was scaled from."""
        if self.mode == "off":
            return output
        cv2 = self._cv2
        src = _as_unit(source)
        out = _as_unit(output)
        gray = _gray(cv2, src)
        prev_src, prev_gray, prev_out = self._prev_src, self._prev_gray, self._prev_out
        if prev_src is None or prev_src.shape != src.shape or prev_out.shape != out.shape:
            result = out
        elif self.mode == "flow_anime" and _held(src, prev_src):
            result = out.copy()
            result[:, :, :3] = prev_out[:, :, :3]
        else:
            result = self._blend(cv2, src, gray, prev_src, prev_gray, prev_out, out)
        self._prev_src, self._prev_gray, self._prev_out = src, gray, result
        return _like(result, output)

    def _blend(self, cv2, src, gray, prev_src, prev_gray, prev_out, out) -> np.ndarray:
        src_h, src_w = gray.shape
        out_h, out_w = out.shape[:2]
        # Backward flow: where each current pixel was in the previous frame.
        flow = cv2.calcOpticalFlowFarneback(gray, prev_gray, None, 0.5, 3, 15, 3, 5, 1.2, 0)
        warped_src, inside_src = _warp(cv2, prev_src, flow)
        error = np.abs(warped_src - src).mean(axis=2)
        confidence = np.clip(1.0 - error / _ERROR_CUTOFF, 0.0, 1.0) * inside_src
        if (out_h, out_w) != (src_h, src_w):
            flow = cv2.resize(flow, (out_w, out_h), interpolation=cv2.INTER_LINEAR)
            flow[:, :, 0] *= out_w / src_w
            flow[:, :, 1] *= out_h / src_h
            confidence = cv2.resize(confidence.astype(np.float32), (out_w, out_h), interpolation=cv2.INTER_LINEAR)
        warped_out, inside_out = _warp(cv2, prev_out, flow)
        weight = (_BLEND[self.mode] * np.clip(confidence, 0.0, 1.0) * inside_out)[:, :, None]
        result = out.copy()
        result[:, :, :3] = (1.0 - weight) * out[:, :, :3] + weight * warped_out[:, :, :3]
        return result


def _held(src: np.ndarray, prev_src: np.ndarray) -> bool:
    return float(np.max(np.abs(src - prev_src))) * 255.0 <= _HELD_TOLERANCE + 1e-3


def _warp(cv2: Any, image: np.ndarray, flow: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    height, width = flow.shape[:2]
    grid_x, grid_y = np.meshgrid(np.arange(width, dtype=np.float32), np.arange(height, dtype=np.float32))
    map_x = grid_x + flow[:, :, 0]
    map_y = grid_y + flow[:, :, 1]
    warped = cv2.remap(
        np.ascontiguousarray(image, dtype=np.float32),
        map_x,
        map_y,
        interpolation=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_REPLICATE,
    )
    inside = (map_x >= 0) & (map_x <= width - 1) & (map_y >= 0) & (map_y <= height - 1)
    return warped, inside.astype(np.float32)


def reduce_flicker(src_frames: Sequence[np.ndarray], out_frames: Sequence[np.ndarray], mode: str) -> list[np.ndarray]:
    """Smooth ``out_frames`` (scaled from ``src_frames``) in order. A 1-frame clip comes back as is."""
    if len(src_frames) != len(out_frames):
        raise AlgorithmError(f"temporal pass got {len(src_frames)} source and {len(out_frames)} output frames.")
    if mode == "off" or len(out_frames) < 2:
        return list(out_frames)
    flicker = FlickerFilter(mode)
    return [flicker.step(src, out) for src, out in zip(src_frames, out_frames, strict=True)]
