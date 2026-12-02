"""AMD FidelityFX FSR 1 (MIT): the 12-tap EASU upscale, then RCAS sharpening.

A numpy port of ``FsrEasuF`` and ``FsrRcasF`` from ``ffx_fsr1.h``
v1.20210629, with exact reciprocals and square roots in place of the
shader's approximations, and clamp-to-edge reads. Both passes run on
premultiplied alpha so a transparent pixel does not bleed color. Alpha takes
the EASU weights and skips RCAS, like FSR_RCAS_PASSTHROUGH_ALPHA.
"""

from __future__ import annotations

import numpy as np

from middleware.src.services.media.gif_upscale.base import AlgorithmError, AlgorithmSpec
from middleware.src.services.media.gif_upscale.classical._support import output_size, prepare_frames
from middleware.src.services.media.gif_upscale.licenses import REPO_LICENSE
from middleware.src.services.media.gif_upscale.registry import register_algorithm

# Taps as (dx, dy) from 'f', the source pixel at floor(position).
#    b c
#  e f g h
#  i j k l
#    n o
_EASU_TAPS = (
    (0, -1),
    (1, -1),
    (-1, 0),
    (0, 0),
    (1, 0),
    (2, 0),
    (-1, 1),
    (0, 1),
    (1, 1),
    (2, 1),
    (0, 2),
    (1, 2),
)
_PAD = 2
_DIR_ZERO = 1.0 / 32768.0
_WEIGHT_EPS = 1e-12
# One EASU row block stays near this many output pixels; each tap holds a few block-sized temporaries.
_BLOCK_PIXELS = 1 << 18
_RCAS_LIMIT = 0.25 - 1.0 / 16.0
# FsrRcasCon(0): zero stops of attenuation, FSR's maximum sharpness.
_RCAS_SHARPNESS = 1.0


def _luma2(rgb: np.ndarray) -> np.ndarray:
    """FSR's luma times two: 0.5 R + G + 0.5 B."""
    return 0.5 * rgb[..., 2] + (0.5 * rgb[..., 0] + rgb[..., 1])


def _edge_length(forward: np.ndarray, backward: np.ndarray) -> np.ndarray:
    """Zero for a gradient reversal (a thin line), one for a monotone step, squared."""
    peak = np.maximum(np.abs(forward), np.abs(backward))
    ratio = np.zeros_like(peak)
    np.divide(np.abs(forward + backward), peak, out=ratio, where=peak > 0.0)
    np.minimum(ratio, 1.0, out=ratio)
    return ratio * ratio


def _analysis(level: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """``FsrEasuSetF``'s '+' terms at every padded pixel but the outer ring.

    The shader bilinearly blends these four quad terms, so computing them once
    per source pixel and blending per output pixel gives the same sums.
    """
    center = level[1:-1, 1:-1]
    left = level[1:-1, :-2]
    right = level[1:-1, 2:]
    up = level[:-2, 1:-1]
    down = level[2:, 1:-1]
    length = _edge_length(right - center, center - left) + _edge_length(down - center, center - up)
    return right - left, down - up, length


def _source_axis(src_len: int, dst_len: int) -> tuple[np.ndarray, np.ndarray]:
    """Floor and fraction of each output pixel center in source pixels.

    Integer math keeps the floor exact. In float32, a sample that lands on a
    source center (every third one at 3x) can fall into the previous cell,
    which moves the 2x2 dering quad.
    """
    numerator = (2 * np.arange(dst_len, dtype=np.int64) + 1) * src_len - dst_len
    denominator = 2 * dst_len
    base = np.floor_divide(numerator, denominator)
    fraction = (numerator - base * denominator) / denominator
    return base.astype(np.intp), fraction.astype(np.float32)


def _bilinear(field: np.ndarray, fy: np.ndarray, fx: np.ndarray, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
    top = field[rows, cols] * (1.0 - fx) + field[rows, cols + 1] * fx
    bottom = field[rows + 1, cols] * (1.0 - fx) + field[rows + 1, cols + 1] * fx
    return top * (1.0 - fy) + bottom * fy


def _easu_block(
    padded: np.ndarray,
    fields: tuple[np.ndarray, np.ndarray, np.ndarray],
    y0: np.ndarray,
    x0: np.ndarray,
    fy: np.ndarray,
    fx: np.ndarray,
) -> np.ndarray:
    dir_field, dir_y_field, len_field = fields
    # Analysis fields drop the outer padded ring, so they sit one row and column in.
    rows = y0 + (_PAD - 1)
    cols = x0 + (_PAD - 1)
    dir_x = _bilinear(dir_field, fy, fx, rows, cols)
    dir_y = _bilinear(dir_y_field, fy, fx, rows, cols)
    length = _bilinear(len_field, fy, fx, rows, cols)

    dir_r = dir_x * dir_x + dir_y * dir_y
    zero = dir_r < _DIR_ZERO
    inv = np.ones_like(dir_r)
    np.divide(1.0, np.sqrt(dir_r), out=inv, where=~zero)
    dir_x = np.where(zero, np.float32(1.0), dir_x) * inv
    dir_y = dir_y * inv
    length = (length * 0.5) ** 2
    # 1 on an axis-aligned edge, sqrt(2) on a diagonal.
    stretch = (dir_x * dir_x + dir_y * dir_y) / np.maximum(np.abs(dir_x), np.abs(dir_y))
    len_x = 1.0 + (stretch - 1.0) * length
    len_y = 1.0 - 0.5 * length
    lobe = 0.5 + ((1.0 / 4.0 - 0.04) - 0.5) * length
    clip = 1.0 / lobe

    height, width = dir_x.shape
    color = np.zeros((height, width, padded.shape[2]), dtype=np.float32)
    total = np.zeros((height, width), dtype=np.float32)
    lo = np.full((height, width, padded.shape[2]), np.inf, dtype=np.float32)
    hi = np.full((height, width, padded.shape[2]), -np.inf, dtype=np.float32)
    for dx, dy in _EASU_TAPS:
        off_x = dx - fx
        off_y = dy - fy
        vx = (off_x * dir_x + off_y * dir_y) * len_x
        vy = (off_y * dir_x - off_x * dir_y) * len_y
        d2 = np.minimum(vx * vx + vy * vy, clip)
        # Lanczos-2 without sin or sqrt: (25/16 (2/5 d2 - 1)^2 - 9/16) * (lobe d2 - 1)^2.
        base = 25.0 / 16.0 * (0.4 * d2 - 1.0) ** 2 - (25.0 / 16.0 - 1.0)
        weight = (base * (lobe * d2 - 1.0) ** 2).astype(np.float32, copy=False)
        sample = padded[y0 + (dy + _PAD), x0 + (dx + _PAD)]
        color += sample * weight[..., None]
        total += weight
        if 0 <= dx <= 1 and 0 <= dy <= 1:
            np.minimum(lo, sample, out=lo)
            np.maximum(hi, sample, out=hi)
    if not np.all(np.isfinite(total) & (np.abs(total) > _WEIGHT_EPS)):
        raise AlgorithmError("fsr1-easu filter weight sum vanished; refusing to fall back.")
    # Dering: clamp to the 2x2 quad around the sample, as FSR does.
    return np.clip(color / total[..., None], lo, hi)


def _easu(premul: np.ndarray, target_w: int, target_h: int) -> np.ndarray:
    src_h, src_w = premul.shape[:2]
    if target_w < src_w or target_h < src_h:
        raise AlgorithmError("fsr1-easu does not downscale.")
    padded = np.pad(premul, ((_PAD, _PAD), (_PAD, _PAD), (0, 0)), mode="edge")
    fields = _analysis(_luma2(padded))
    y0, fy = _source_axis(src_h, target_h)
    x0, fx = _source_axis(src_w, target_w)
    out = np.empty((target_h, target_w, premul.shape[2]), dtype=np.float32)
    step = max(1, _BLOCK_PIXELS // max(target_w, 1))
    for start in range(0, target_h, step):
        stop = min(target_h, start + step)
        rows = slice(start, stop)
        out[rows] = _easu_block(padded, fields, y0[rows, None], x0[None, :], fy[rows, None], fx[None, :])
    return out


def _rcas(rgb: np.ndarray) -> np.ndarray:
    """``FsrRcasF``: one negative lobe on the 5-tap cross, shared by R, G and B.

    Each channel's lobe is the strongest that keeps that channel inside 0..1
    given the ring's min and max; the weakest of the three wins, capped at
    FSR_RCAS_LIMIT. A flat ring gives back the center unchanged.
    """
    padded = np.pad(rgb, ((1, 1), (1, 1), (0, 0)), mode="edge")
    north = padded[:-2, 1:-1]
    south = padded[2:, 1:-1]
    west = padded[1:-1, :-2]
    east = padded[1:-1, 2:]
    ring_min = np.minimum(np.minimum(north, south), np.minimum(west, east))
    ring_max = np.maximum(np.maximum(north, south), np.maximum(west, east))
    # A zero divisor means that side cannot clip, so it sets no limit.
    hit_min = np.full_like(rgb, np.inf)
    np.divide(np.minimum(ring_min, rgb), 4.0 * ring_max, out=hit_min, where=ring_max > 0.0)
    peak = 4.0 * ring_min - 4.0
    hit_max = np.full_like(rgb, -np.inf)
    np.divide(1.0 - np.maximum(ring_max, rgb), peak, out=hit_max, where=peak < 0.0)
    lobe = np.maximum(-hit_min, hit_max).max(axis=-1, keepdims=True)
    lobe = np.clip(lobe, -_RCAS_LIMIT, 0.0) * _RCAS_SHARPNESS
    return (lobe * (north + south + west + east) + rgb) / (4.0 * lobe + 1.0)


def _upscale_frame(frame: np.ndarray, target_w: int, target_h: int) -> np.ndarray:
    premul = frame.copy()
    premul[..., :3] *= premul[..., 3:4]
    scaled = _easu(premul, target_w, target_h)
    scaled[..., :3] = _rcas(scaled[..., :3])
    alpha = scaled[..., 3:4]
    rgb = np.zeros_like(scaled[..., :3])
    np.divide(scaled[..., :3], alpha, out=rgb, where=alpha > 1e-6)
    scaled[..., :3] = rgb
    return np.clip(scaled, 0.0, 1.0).astype(np.float32, copy=False)


def upscale(frames: list[np.ndarray], scale: float, opts: dict) -> list[np.ndarray]:
    prepared = prepare_frames(frames)
    if not prepared:
        return []
    scaled: list[np.ndarray] = []
    for frame in prepared:
        target_w, target_h = output_size(
            frame.shape[0],
            frame.shape[1],
            scale,
            opts,
            algorithm_id="fsr1-easu",
            allowed=frozenset(),
            downscale=False,
        )
        scaled.append(_upscale_frame(frame, target_w, target_h))
    return scaled


register_algorithm(
    AlgorithmSpec(
        id="fsr1-easu",
        family="classical",
        content="any",
        kind="classical",
        supports_scale=frozenset(),
        supports_downscale=False,
        needs_gpu=False,
        vram_mb_estimate=0,
        license=REPO_LICENSE,
        weights_sha256=None,
        available=lambda: (True, ""),
    ),
    upscale,
)
