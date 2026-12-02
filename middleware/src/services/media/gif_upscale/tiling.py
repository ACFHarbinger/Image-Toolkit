"""Overlap tiles with a feather blend, and shrink the tile after a memory error."""

from __future__ import annotations

import math
import sys
from collections.abc import Callable

import numpy as np

TileFn = Callable[[np.ndarray], np.ndarray]


def process_tiled(
    frame: np.ndarray,
    function: TileFn,
    *,
    scale: float = 1,
    tile: int = 256,
    overlap: int = 16,
    min_tile: int = 32,
) -> np.ndarray:
    """Run ``function`` on overlapping tiles of an HxW(xC) ``frame`` and blend the results.

    ``function`` must turn an hxw tile into an (h*scale)x(w*scale) one, and
    ``scale`` must be a whole number (2.0 is fine). ``tile`` and ``overlap`` are
    in source pixels; ``overlap`` is capped at half a tile.
    The outer quarter of each overlap is dropped on both sides (tile-border
    artefacts) and the middle half cross-fades, so a kernel whose radius is at
    most ``overlap // 4`` source pixels gives the untiled result.

    An out-of-memory error, host or CUDA, restarts the frame with tiles half as wide.
    """
    factor = _integer_scale(scale)
    if tile < 1 or min_tile < 1:
        raise ValueError("tile size must be positive")
    if overlap < 0:
        raise ValueError("overlap must not be negative")
    size = tile
    while True:
        try:
            return _stitch(frame, function, factor, size, min(overlap, size // 2))
        except Exception as exc:
            if size <= min_tile or not _is_out_of_memory(exc):
                raise
        # Retry outside the handler so the failed tile's tensors are already freed.
        size = max(min_tile, size // 2)


def _integer_scale(scale: float) -> int:
    # Fractional scales put tile origins between output pixels, so seams cannot line up.
    try:
        factor = int(scale)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"tiling needs a positive integer scale, got {scale!r}") from exc
    if factor < 1 or factor != scale:
        raise ValueError(f"tiling needs a positive integer scale, got {scale!r}")
    return factor


def _is_out_of_memory(exc: BaseException) -> bool:
    if isinstance(exc, MemoryError):
        return True
    # A tile function that raises a torch error has already imported torch.
    torch = sys.modules.get("torch")
    cuda_oom = getattr(torch, "OutOfMemoryError", None) if torch is not None else None
    if isinstance(cuda_oom, type) and isinstance(exc, cuda_oom):
        return True
    # Older torch, cuDNN and MPS report it as a plain RuntimeError.
    return isinstance(exc, RuntimeError) and "out of memory" in str(exc).lower()


def _stitch(frame: np.ndarray, function: TileFn, scale: int, tile: int, overlap: int) -> np.ndarray:
    height, width = frame.shape[:2]
    rows = _spans(height, tile, overlap)
    cols = _spans(width, tile, overlap)
    row_weights = _weights(rows, height, overlap, scale)
    col_weights = _weights(cols, width, overlap, scale)
    output = np.zeros(0, dtype=np.float32)
    dtype = output.dtype
    for (top, bottom), weight_y in zip(rows, row_weights, strict=True):
        for (left, right), weight_x in zip(cols, col_weights, strict=True):
            piece = np.asarray(function(frame[top:bottom, left:right]))
            expected = ((bottom - top) * scale, (right - left) * scale)
            if piece.shape[:2] != expected:
                raise ValueError(
                    f"tiled function returned {piece.shape[0]}x{piece.shape[1]} for a "
                    f"{bottom - top}x{right - left} tile at scale {scale}, not {expected[0]}x{expected[1]}"
                )
            if not output.size:
                # The function decides the output channels and dtype, as it would untiled.
                dtype = piece.dtype
                shape = (height * scale, width * scale, *piece.shape[2:])
                output = np.zeros(shape, dtype=np.promote_types(dtype, np.float32))
            window = (weight_y[:, None] * weight_x[None, :]).reshape(expected + (1,) * (piece.ndim - 2))
            output[top * scale : bottom * scale, left * scale : right * scale] += piece * window
    if np.issubdtype(dtype, np.integer):
        limits = np.iinfo(dtype)
        output = np.clip(np.rint(output), limits.min, limits.max)
    return output.astype(dtype, copy=False)


def _spans(length: int, tile: int, overlap: int) -> list[tuple[int, int]]:
    """The fewest full-size tiles whose neighbours share at least ``overlap`` pixels, spread evenly.

    Ending the last tile flush with the frame means no tile is a sliver.
    """
    if length <= tile:
        return [(0, length)]
    count = math.ceil((length - overlap) / (tile - overlap))
    last = length - tile
    return [(start, start + tile) for start in (index * last // (count - 1) for index in range(count))]


def _weights(spans: list[tuple[int, int]], length: int, overlap: int, scale: int) -> list[np.ndarray]:
    """1-D weights per tile in output pixels, normalised so the tiles sum to one."""
    margin = (overlap // 4) * scale
    ramp_length = overlap * scale - 2 * margin
    ramp = (np.arange(ramp_length, dtype=np.float32) + 0.5) / max(ramp_length, 1)
    weights: list[np.ndarray] = []
    total = np.zeros(length * scale, dtype=np.float32)
    for start, end in spans:
        weight = np.ones((end - start) * scale, dtype=np.float32)
        if start > 0:
            weight[:margin] = 0.0
            weight[margin : margin + ramp_length] *= ramp
        if end < length:
            stop = weight.size - margin
            weight[stop:] = 0.0
            weight[stop - ramp_length : stop] *= ramp[::-1]
        total[start * scale : end * scale] += weight
        weights.append(weight)
    for (start, end), weight in zip(spans, weights, strict=True):
        weight /= total[start * scale : end * scale]
    return weights
