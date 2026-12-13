"""Palette indexing shared by the GIF writer and the GPU batcher.

Nearest-color lookup (exact BLAS or a 7-bit LUT) and the position-stable Bayer
grid do not know about the GIF container. They live here so the container
writer stays under the line limit and the GPU path can warm the same caches.
"""

from __future__ import annotations

import numpy as np

from middleware.src.services.media.gif_upscale.base import AlgorithmError

_BAYER_8 = np.array(
    [
        [0, 32, 8, 40, 2, 34, 10, 42],
        [48, 16, 56, 24, 50, 18, 58, 26],
        [12, 44, 4, 36, 14, 46, 6, 38],
        [60, 28, 52, 20, 62, 30, 54, 22],
        [3, 35, 11, 43, 1, 33, 9, 41],
        [51, 19, 59, 27, 49, 17, 57, 25],
        [15, 47, 7, 39, 13, 45, 5, 37],
        [63, 31, 55, 23, 61, 29, 53, 21],
    ],
    dtype=np.float32,
)

_BAYER_OFFSET_TILE = (((_BAYER_8 + 0.5) / 64.0 - 0.5) * 24.0).astype(np.float32)
_LUT_GRID_128 = np.arange(128, dtype=np.float32) * np.float32(255.0 / 127.0)
_BAYER_CACHE: dict[tuple[int, int], np.ndarray] = {}
_LUT_CACHE: dict[tuple[tuple[int, ...], bytes], np.ndarray] = {}
_CACHE_LIMIT = 4


def _normalize_quality(quality: str | None) -> str:
    mode = "balanced" if quality is None else str(quality).strip().lower()
    if mode not in {"exact", "balanced", "fast"}:
        raise AlgorithmError(f"Unknown palette indexing quality {quality!r}.")
    return mode


def _bayer_grid(height: int, width: int) -> np.ndarray:
    """Return the cached ``(height, width)`` float32 Bayer offset grid."""
    key = (int(height), int(width))
    cached = _BAYER_CACHE.get(key)
    if cached is not None:
        return cached
    tiles_y = (height + 7) // 8
    tiles_x = (width + 7) // 8
    grid = np.ascontiguousarray(np.tile(_BAYER_OFFSET_TILE, (tiles_y, tiles_x))[:height, :width], dtype=np.float32)
    if len(_BAYER_CACHE) >= _CACHE_LIMIT:
        _BAYER_CACHE.pop(next(iter(_BAYER_CACHE)))
    _BAYER_CACHE[key] = grid
    return grid


def build_palette_lut(palette: np.ndarray) -> np.ndarray:
    """Build (or fetch from cache) the flat ``128^3`` uint8 7-bit RGB -> palette index LUT."""
    pal = np.ascontiguousarray(palette, dtype=np.float32)
    if pal.ndim != 2 or pal.shape[1] != 3 or pal.shape[0] < 1:
        raise AlgorithmError(f"Palette must have shape (K, 3), got {pal.shape}.")
    key = (pal.shape, pal.tobytes())
    cached = _LUT_CACHE.get(key)
    if cached is not None:
        return cached
    dr = (_LUT_GRID_128[:, None] - pal[None, :, 0]) ** 2
    dg = (_LUT_GRID_128[:, None] - pal[None, :, 1]) ** 2
    db = (_LUT_GRID_128[:, None] - pal[None, :, 2]) ** 2
    dgb = np.ascontiguousarray((dg[:, None, :] + db[None, :, :]).reshape(16384, pal.shape[0]), dtype=np.float32)
    lut = np.empty((128, 16384), dtype=np.uint8)
    buf = np.empty_like(dgb)
    for r_index in range(128):
        np.add(dgb, dr[r_index], out=buf)
        # argmin breaks ties deterministically by picking the lowest palette index.
        lut[r_index] = buf.argmin(axis=1)
    flat_lut = lut.reshape(-1)
    if len(_LUT_CACHE) >= _CACHE_LIMIT:
        _LUT_CACHE.pop(next(iter(_LUT_CACHE)))
    _LUT_CACHE[key] = flat_lut
    return flat_lut


def _indexes(
    rgb: np.ndarray,
    palette: np.ndarray,
    dither: str,
    *,
    quality: str = "balanced",
    lut: np.ndarray | None = None,
) -> np.ndarray:
    mode = _normalize_quality(quality)
    if mode == "exact":
        return _indexes_exact(rgb, palette, dither)
    active_lut = build_palette_lut(palette) if lut is None else lut
    return _indexes_lut(rgb, active_lut, dither)


def _indexes_exact(rgb: np.ndarray, palette: np.ndarray, dither: str) -> np.ndarray:
    """Exact nearest-color lookup via BLAS identity ``0.5*||p||^2 - x @ p.T``."""
    pal = np.ascontiguousarray(palette, dtype=np.float32)
    adjusted = rgb.astype(np.float32)
    if dither == "ordered":
        height, width = rgb.shape[:2]
        adjusted = adjusted + _bayer_grid(height, width)[:, :, None]
    flat = np.ascontiguousarray(adjusted.reshape(-1, 3), dtype=np.float32)
    half = np.float32(0.5) * (pal**2).sum(axis=1)
    chosen = np.empty(flat.shape[0], dtype=np.uint8)
    step = 65536
    for start in range(0, flat.shape[0], step):
        chunk = flat[start : start + step]
        scores = half[None, :] - chunk @ pal.T
        # argmin breaks ties deterministically by picking the lowest palette index.
        chosen[start : start + step] = scores.argmin(axis=1).astype(np.uint8)
    return chosen.reshape(rgb.shape[:2])


def _indexes_lut(rgb: np.ndarray, lut: np.ndarray, dither: str) -> np.ndarray:
    """7-bit (128^3) lookup table with L3-resident per-channel shift accumulation."""
    height, width = rgb.shape[:2]
    scale = np.float32(127.0 / 255.0)
    if dither != "ordered":
        q_table = np.rint(np.arange(256, dtype=np.float32) * scale).astype(np.int32)
        key = (q_table[rgb[:, :, 0]] << 14) | (q_table[rgb[:, :, 1]] << 7) | q_table[rgb[:, :, 2]]
        return lut[key]
    bayer = _bayer_grid(height, width)
    buf = np.empty((height, width), dtype=np.float32)
    q = np.empty((height, width), dtype=np.int32)
    key = np.zeros((height, width), dtype=np.int32)
    for channel, shift in ((0, 14), (1, 7), (2, 0)):
        np.add(rgb[:, :, channel], bayer, out=buf, casting="unsafe")
        np.clip(buf, 0.0, 255.0, out=buf)
        np.multiply(buf, scale, out=buf)
        np.rint(buf, out=buf)
        np.copyto(q, buf, casting="unsafe")
        if shift:
            q <<= shift
        key |= q
    return lut[key]
