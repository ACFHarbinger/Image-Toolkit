"""xBRZ 2x-6x: a NumPy port of Zenju's xBRZ 1.4 in ARGB mode.

Derived from HqMAME xBRZ, Copyright (C) Zenju, as vendored in PPSSPP
ext/xbrz/xbrz.cpp at a66cb1237d747ed07deb9933f7d3c3a60d400c18. xBRZ is GPL-3.0
with the author's exception for linking with MAME. This file is a derived work
under the same terms, kept apart from the MIT scalers in ``pixel.py``.

Input and output are HxWx4 RGBA integer arrays (0..255). The math is the
reference's 8-bit integer math, including the halved-precision YCbCr distance
table, so the result matches the compiled C++ byte for byte.
"""

from __future__ import annotations

import numpy as np

_EQUAL_COLOR_TOLERANCE = 30.0
_DOMINANT_DIRECTION_THRESHOLD = 3.6
_STEEP_DIRECTION_THRESHOLD = 2.2
_CENTER_WEIGHT = 4
_K_B = 0.0593  # ITU-R BT.2020
_K_R = 0.2627
_K_G = 1 - _K_B - _K_R
_SCALE_B = 0.5 / (1 - _K_B)
_SCALE_R = 0.5 / (1 - _K_R)

_NONE, _NORMAL, _DOMINANT = 0, 1, 2
# Kernel_3x3 getters for ROT_90: a<-g, b<-d, c<-a, d<-h, e<-e, f<-b, g<-i, h<-f, i<-c.
_TURN_3X3 = (6, 3, 0, 7, 4, 1, 8, 5, 2)

# Scaler{N}x blend steps in the ROT_0 frame: (row, col, M, N) mixes the line color
# in at M/N; M == N overwrites. Steep lines are the shallow steps mirrored.
_SHALLOW = {
    2: ((1, 0, 1, 4), (1, 1, 3, 4)),
    3: ((2, 0, 1, 4), (1, 2, 1, 4), (2, 1, 3, 4), (2, 2, 1, 1)),
    4: ((3, 0, 1, 4), (2, 2, 1, 4), (3, 1, 3, 4), (2, 3, 3, 4), (3, 2, 1, 1), (3, 3, 1, 1)),
    5: (
        (4, 0, 1, 4), (3, 2, 1, 4), (2, 4, 1, 4), (4, 1, 3, 4), (3, 3, 3, 4),
        (4, 2, 1, 1), (4, 3, 1, 1), (4, 4, 1, 1), (3, 4, 1, 1),
    ),
    6: (
        (5, 0, 1, 4), (4, 2, 1, 4), (3, 4, 1, 4), (5, 1, 3, 4), (4, 3, 3, 4), (3, 5, 3, 4),
        (5, 2, 1, 1), (5, 3, 1, 1), (5, 4, 1, 1), (5, 5, 1, 1), (4, 4, 1, 1), (4, 5, 1, 1),
    ),
}  # fmt: skip
_BOTH = {
    2: ((1, 0, 1, 4), (0, 1, 1, 4), (1, 1, 5, 6)),
    3: ((2, 0, 1, 4), (0, 2, 1, 4), (2, 1, 3, 4), (1, 2, 3, 4), (2, 2, 1, 1)),
    4: ((3, 1, 3, 4), (1, 3, 3, 4), (3, 0, 1, 4), (0, 3, 1, 4), (2, 2, 1, 3), (3, 3, 1, 1), (3, 2, 1, 1), (2, 3, 1, 1)),
    5: (
        (0, 4, 1, 4), (2, 3, 1, 4), (1, 4, 3, 4), (4, 0, 1, 4), (3, 2, 1, 4), (4, 1, 3, 4), (3, 3, 2, 3),
        (2, 4, 1, 1), (3, 4, 1, 1), (4, 4, 1, 1), (4, 2, 1, 1), (4, 3, 1, 1),
    ),
    6: (
        (0, 5, 1, 4), (2, 4, 1, 4), (1, 5, 3, 4), (3, 4, 3, 4), (5, 0, 1, 4), (4, 2, 1, 4), (5, 1, 3, 4), (4, 3, 3, 4),
        (2, 5, 1, 1), (3, 5, 1, 1), (4, 5, 1, 1), (5, 5, 1, 1), (4, 4, 1, 1), (5, 4, 1, 1), (5, 2, 1, 1), (5, 3, 1, 1),
    ),
}  # fmt: skip
_DIAGONAL = {
    2: ((1, 1, 1, 2),),
    3: ((1, 2, 1, 8), (2, 1, 1, 8), (2, 2, 7, 8)),
    4: ((3, 2, 1, 2), (2, 3, 1, 2), (3, 3, 1, 1)),
    5: ((4, 2, 1, 8), (3, 3, 1, 8), (2, 4, 1, 8), (4, 3, 7, 8), (3, 4, 7, 8), (4, 4, 1, 1)),
    6: ((5, 3, 1, 2), (4, 4, 1, 2), (3, 5, 1, 2), (4, 5, 1, 1), (5, 5, 1, 1), (5, 4, 1, 1)),
}
_CORNER = {
    2: ((1, 1, 21, 100),),
    3: ((2, 2, 45, 100),),
    4: ((3, 3, 68, 100), (3, 2, 9, 100), (2, 3, 9, 100)),
    5: ((4, 4, 86, 100), (4, 3, 23, 100), (3, 4, 23, 100)),
    6: ((5, 5, 97, 100), (4, 5, 42, 100), (5, 4, 42, 100), (5, 3, 6, 100), (3, 5, 6, 100)),
}
SCALES = tuple(sorted(_SHALLOW))


def _steep(steps: tuple[tuple[int, int, int, int], ...]) -> tuple[tuple[int, int, int, int], ...]:
    return tuple((col, row, m, n) for row, col, m, n in steps)


def _same(left: np.ndarray, right: np.ndarray) -> np.ndarray:
    """The reference compares packed 32-bit pixels, alpha included."""
    return np.all(left == right, axis=-1)


def _dist(left: np.ndarray, right: np.ndarray) -> np.ndarray:
    """ColorDistanceARGB over DistYCbCrBuffer.

    The buffer stores each channel difference as one byte, (d + 255) // 2, so equal
    colors sit at distance 1, not 0, and the square root is kept as float32.
    """

    diff = ((left[..., :3] - right[..., :3] + 255) // 2) * 2 - 255
    r_diff, g_diff, b_diff = diff[..., 0], diff[..., 1], diff[..., 2]
    y = _K_R * r_diff + _K_G * g_diff + _K_B * b_diff
    c_b = _SCALE_B * (b_diff - y)
    c_r = _SCALE_R * (r_diff - y)
    dist = np.sqrt(y * y + c_b * c_b + c_r * c_r).astype(np.float32).astype(np.float64)
    a1 = left[..., 3] / 255.0
    a2 = right[..., 3] / 255.0
    low = np.minimum(a1, a2)
    return low * dist + 255 * (np.maximum(a1, a2) - low)


def _eq(left: np.ndarray, right: np.ndarray) -> np.ndarray:
    return _dist(left, right) < _EQUAL_COLOR_TOLERANCE


def _corner_blends(src: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """preProcessCorners for every 4x4 window, regrouped per pixel as (TL, TR, BR, BL).

    Kernel reads clamp to the edge. Corners left of column 0 or above row 0 are
    never evaluated by the reference, so they stay BLEND_NONE.
    """

    height, width = src.shape[:2]
    pad = np.pad(src, ((1, 2), (1, 2), (0, 0)), mode="edge")

    def at(row: int, col: int) -> np.ndarray:
        return pad[row : row + height, col : col + width]

    b, c = at(0, 1), at(0, 2)
    e, f, g, h = at(1, 0), at(1, 1), at(1, 2), at(1, 3)
    i, j, k, l = at(2, 0), at(2, 1), at(2, 2), at(2, 3)
    n, o = at(3, 1), at(3, 2)

    same_fg, same_jk, same_fj, same_gk = _same(f, g), _same(j, k), _same(f, j), _same(g, k)
    live = ~((same_fg & same_jk) | (same_fj & same_gk))
    jg = _dist(i, f) + _dist(f, c) + _dist(n, k) + _dist(k, h) + _CENTER_WEIGHT * _dist(j, g)
    fk = _dist(e, j) + _dist(j, o) + _dist(b, g) + _dist(g, l) + _CENTER_WEIGHT * _dist(f, k)

    along_fk = live & (jg < fk)
    level_fk = np.where(_DOMINANT_DIRECTION_THRESHOLD * jg < fk, _DOMINANT, _NORMAL).astype(np.uint8)
    along_jg = live & (fk < jg)
    level_jg = np.where(_DOMINANT_DIRECTION_THRESHOLD * fk < jg, _DOMINANT, _NORMAL).astype(np.uint8)

    blend_f = np.where(along_fk & ~same_fg & ~same_fj, level_fk, _NONE).astype(np.uint8)
    blend_k = np.where(along_fk & ~same_jk & ~same_gk, level_fk, _NONE).astype(np.uint8)
    blend_j = np.where(along_jg & ~same_fj & ~same_jk, level_jg, _NONE).astype(np.uint8)
    blend_g = np.where(along_jg & ~same_fg & ~same_gk, level_jg, _NONE).astype(np.uint8)

    top_left = np.zeros_like(blend_f)
    top_left[1:, 1:] = blend_k[:-1, :-1]
    top_right = np.zeros_like(blend_f)
    top_right[1:, :] = blend_j[:-1, :]
    bottom_left = np.zeros_like(blend_f)
    bottom_left[:, 1:] = blend_g[:, :-1]
    return top_left, top_right, blend_f, bottom_left


def _kernel_3x3(src: np.ndarray) -> tuple[np.ndarray, ...]:
    height, width = src.shape[:2]
    pad = np.pad(src, ((1, 1), (1, 1), (0, 0)), mode="edge")
    return tuple(pad[row : row + height, col : col + width] for row in range(3) for col in range(3))


def _gradient(front: np.ndarray, back: np.ndarray, m: int, n: int) -> np.ndarray:
    """gradientARGB: color weighted by alpha, so transparent pixels add no hue."""

    weight_front = front[:, 3] * m
    weight_back = back[:, 3] * (n - m)
    weight_sum = weight_front + weight_back
    rgb = (front[:, :3] * weight_front[:, None] + back[:, :3] * weight_back[:, None]) // np.maximum(weight_sum, 1)[
        :, None
    ]
    out = np.concatenate([rgb, (weight_sum // n)[:, None]], axis=1)
    out[weight_sum == 0] = 0
    return out


def _source_cell(rotation: int, row: int, col: int, size: int) -> tuple[int, int]:
    """OutputMatrix::ref for a rotated view (MatrixRotation, applied ``rotation`` times)."""

    for _ in range(rotation):
        row, col = size - 1 - col, row
    return row, col


def _line_cases(kernel: tuple[np.ndarray, ...], top_right, bottom_right, bottom_left):
    """blendPixel's choice for one rotation: blend color and the step list per pixel."""

    _a, b, c, d, e, f, g, h, i = kernel
    dominant = bottom_right >= _DOMINANT
    # Skip a second blend in an adjacent rotation, and L-shapes ("mario mushroom eyes").
    blocked = (
        ((top_right != _NONE) & ~_eq(e, g))
        | ((bottom_left != _NONE) & ~_eq(e, c))
        | (~_eq(e, i) & _eq(g, h) & _eq(h, i) & _eq(i, f) & _eq(f, c))
    )
    line = dominant | ~blocked
    color = np.where((_dist(e, f) <= _dist(e, h))[:, None], f, h)
    fg = _dist(f, g)
    hc = _dist(h, c)
    shallow = (_STEEP_DIRECTION_THRESHOLD * fg <= hc) & ~_same(e, g) & ~_same(d, g)
    steep = (_STEEP_DIRECTION_THRESHOLD * hc <= fg) & ~_same(e, c) & ~_same(b, c)
    cases = (
        (~line, "corner"),
        (line & shallow & steep, "both"),
        (line & shallow & ~steep, "shallow"),
        (line & ~shallow & steep, "steep"),
        (line & ~shallow & ~steep, "diagonal"),
    )
    return color, cases


def _steps(factor: int, case: str) -> tuple[tuple[int, int, int, int], ...]:
    if case == "shallow":
        return _SHALLOW[factor]
    if case == "steep":
        return _steep(_SHALLOW[factor])
    if case == "both":
        return _BOTH[factor]
    if case == "diagonal":
        return _DIAGONAL[factor]
    return _CORNER[factor]


def _blend_rotation(blocks: np.ndarray, kernel, corners, rotation: int, factor: int) -> None:
    _top_left, top_right, bottom_right, bottom_left = corners
    ys, xs = np.nonzero(bottom_right >= _NORMAL)
    if ys.size == 0:
        return
    picked = tuple(item[ys, xs] for item in kernel)
    color, cases = _line_cases(picked, top_right[ys, xs], bottom_right[ys, xs], bottom_left[ys, xs])
    for mask, case in cases:
        if not mask.any():
            continue
        rows, cols, front = ys[mask], xs[mask], color[mask]
        for row, col, m, n in _steps(factor, case):
            cell_row, cell_col = _source_cell(rotation, row, col, factor)
            if m == n:
                blocks[rows, cols, cell_row, cell_col] = front
            else:
                back = blocks[rows, cols, cell_row, cell_col]
                blocks[rows, cols, cell_row, cell_col] = _gradient(front, back, m, n)


def scale(rgba: np.ndarray, factor: int) -> np.ndarray:
    """Scale one HxWx4 0..255 RGBA frame by ``factor`` (2..6). Returns int64 RGBA."""

    if factor not in _SHALLOW:
        raise ValueError(f"xBRZ supports factors {SCALES}, not {factor}")
    src = np.asarray(rgba, dtype=np.int64)
    height, width = src.shape[:2]
    blocks = np.broadcast_to(src[:, :, None, None, :], (height, width, factor, factor, 4)).copy()
    corners = _corner_blends(src)
    if any(item.any() for item in corners):
        kernel = _kernel_3x3(src)
        for rotation in range(4):
            _blend_rotation(blocks, kernel, corners, rotation, factor)
            kernel = tuple(kernel[index] for index in _TURN_3X3)
            # rotateBlendInfo<ROT_90>: the new top-left corner is the old bottom-left.
            corners = (corners[3], corners[0], corners[1], corners[2])
    return blocks.transpose(0, 2, 1, 3, 4).reshape(height * factor, width * factor, 4)
