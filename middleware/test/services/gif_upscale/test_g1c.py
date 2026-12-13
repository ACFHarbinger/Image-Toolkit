"""Pixel-art scalers: Scale2x/3x, EPX, xBRZ 2x-6x, hq2x-hq4x, integer nearest."""

from __future__ import annotations

import hashlib

import numpy as np
import pytest
from middleware.src.services.media.gif_upscale.base import AlgorithmError
from middleware.src.services.media.gif_upscale.classical.pixel import looks_like_pixel_art
from middleware.src.services.media.gif_upscale.licenses import LICENSES, REPO_LICENSE
from middleware.src.services.media.gif_upscale.registry import get_algorithm, list_algorithms

_RED = (1.0, 0.0, 0.0, 1.0)
_BLACK = (0.0, 0.0, 0.0, 1.0)
_WHITE = (1.0, 1.0, 1.0, 1.0)
_SOLID = (0.2, 0.4, 0.6, 0.8)


def _fill(height: int, width: int, color: tuple[float, float, float, float]) -> np.ndarray:
    frame = np.empty((height, width, 4), dtype=np.float32)
    frame[:] = color
    return frame


def _up(algorithm_id: str, frames: list[np.ndarray], scale: float, size: tuple[int, int] | None = None):
    opts: dict = {} if size is None else {"size": size}
    result = get_algorithm(algorithm_id).upscale(frames, scale, opts)
    assert len(result) == len(frames)
    return result


def _nearest(frame: np.ndarray, factor: int) -> np.ndarray:
    return np.repeat(np.repeat(frame, factor, axis=0), factor, axis=1)


@pytest.mark.parametrize(
    ("algorithm_id", "scales", "spdx"),
    [
        ("scale2x", frozenset({2.0}), REPO_LICENSE),
        ("scale3x", frozenset({3.0}), REPO_LICENSE),
        ("epx", frozenset({2.0}), REPO_LICENSE),
        ("xbrz", frozenset({2.0, 3.0, 4.0, 5.0, 6.0}), "GPL-3.0-only"),
        ("hqx", frozenset({2.0, 3.0, 4.0}), "LGPL-2.1-or-later"),
        ("integer-nearest", frozenset(), REPO_LICENSE),
    ],
)
def test_pixel_specs(algorithm_id: str, scales: frozenset[float], spdx: str) -> None:
    spec = get_algorithm(algorithm_id).spec
    assert spec.kind == "classical"
    assert spec.content == "pixel"
    assert spec.family == "pixel"
    assert spec.license == spdx
    assert spec.needs_gpu is False
    assert spec.vram_mb_estimate == 0
    assert spec.weights_sha256 is None
    assert spec.supports_scale == scales
    assert spec.supports_downscale is False
    available, reason = spec.available()
    assert available is True
    assert reason == ""


def test_detector_is_not_registered() -> None:
    ids = {row["id"] for row in list_algorithms()}
    assert "looks_like_pixel_art" not in ids
    assert "looks-like-pixel-art" not in ids


def test_scale2x_corner_changes_one_product_and_solid_stays_solid() -> None:
    # Center E is black, with B and D red, so E0 copies D. Nearest would stay black.
    frame = _fill(3, 3, _BLACK)
    frame[0, 0] = _RED
    frame[0, 1] = _RED
    frame[1, 0] = _RED
    out = _up("scale2x", [frame], 2.0, (6, 6))[0]
    assert out.shape == (6, 6, 4)
    assert np.array_equal(out[2, 2], np.array(_RED, dtype=np.float32))
    assert np.array_equal(out[2, 3], np.array(_BLACK, dtype=np.float32))
    assert np.array_equal(out[3, 2], np.array(_BLACK, dtype=np.float32))
    assert np.array_equal(out[3, 3], np.array(_BLACK, dtype=np.float32))

    solid = _fill(4, 5, _SOLID)
    scaled = _up("scale2x", [solid, _fill(4, 5, _RED)], 2.0, (10, 8))
    assert np.all(scaled[0] == np.array(_SOLID, dtype=np.float32))
    assert np.all(scaled[1] == np.array(_RED, dtype=np.float32))


def test_scale2x_rejects_a_different_scale() -> None:
    frame = _fill(2, 2, _SOLID)
    with pytest.raises(AlgorithmError, match="scale2x"):
        _up("scale2x", [frame], 3.0, (6, 6))
    with pytest.raises(AlgorithmError, match="scale2x"):
        _up("scale2x", [frame], 3.0)


def test_scale3x_solid_stays_solid_and_a_horizontal_line_stays_a_bar() -> None:
    solid = _fill(3, 4, _SOLID)
    assert np.all(_up("scale3x", [solid], 3.0, (12, 9))[0] == np.array(_SOLID, dtype=np.float32))

    frame = _fill(5, 7, _BLACK)
    frame[2, 1:6] = _RED
    out = _up("scale3x", [frame], 3.0, (21, 15))[0]
    assert out.shape == (15, 21, 4)
    bar = out[6:9, 3:18]
    assert np.all(bar == np.array(_RED, dtype=np.float32))
    outside = out.copy()
    outside[6:9, 3:18] = _BLACK
    assert np.all(outside == np.array(_BLACK, dtype=np.float32))
    assert set(map(tuple, out.reshape(-1, 4).tolist())) <= {_RED, _BLACK}


def test_scale3x_rejects_scale_two() -> None:
    frame = _fill(2, 2, _RED)
    with pytest.raises(AlgorithmError, match="scale3x"):
        _up("scale3x", [frame], 2.0, (4, 4))


def test_epx_solid_stays_solid_and_differs_from_nearest() -> None:
    solid = _fill(3, 3, _SOLID)
    assert np.all(_up("epx", [solid], 2.0, (6, 6))[0] == np.array(_SOLID, dtype=np.float32))

    frame = _fill(3, 3, _BLACK)
    frame[0, 0] = _RED
    frame[0, 1] = _RED
    frame[1, 0] = _RED
    out = _up("epx", [frame], 2.0, (6, 6))[0]
    assert not np.array_equal(out, _nearest(frame, 2))
    assert np.array_equal(out[2, 2], np.array(_RED, dtype=np.float32))
    colors = {tuple(pixel) for pixel in out.reshape(-1, 4)}
    assert colors <= {_RED, _BLACK}


def test_xbrz_solid_stays_solid_and_a_diagonal_step_blends() -> None:
    solid = _fill(4, 4, _SOLID)
    assert np.all(_up("xbrz", [solid], 2.0, (8, 8))[0] == np.array(_SOLID, dtype=np.float32))

    # Bright 2x2 in the bottom-right. Pixel (1, 1) has dark diagonal neighbor (0, 0).
    frame = _fill(3, 3, _BLACK)
    frame[1:, 1:] = _WHITE
    out = _up("xbrz", [frame], 2.0, (6, 6))[0]
    corner = out[2:4, 2:4, :3]
    assert np.any((corner > 0.0) & (corner < 1.0))
    assert np.all((out[..., :3] >= 0.0) & (out[..., :3] <= 1.0))
    assert not np.array_equal(out, _nearest(frame, 2))


# Asymmetric sprite with steep, shallow and diagonal edges on a transparent field.
_SPRITE = (
    "..............",
    ".kk...........",
    ".kwk......rr..",
    "..kwk....rrrr.",
    "...kwk..rrggr.",
    "....kwkrrgg...",
    ".....kwkgg....",
    "......kwk.....",
    ".....bbkwk....",
    "....bb..kwk...",
    "...bb....kk...",
    "..bbbbbbb.....",
)
_PALETTE = {
    ".": (0, 0, 0, 0),
    "k": (20, 20, 20, 255),
    "w": (235, 235, 220, 255),
    "r": (200, 40, 40, 255),
    "g": (60, 180, 60, 255),
    "b": (50, 90, 220, 255),
}
_BACKDROP = (40, 60, 120, 255)

# sha256[:16] of the uint8 output of the compiled references on _SPRITE: PPSSPP
# ext/xbrz/xbrz.cpp at a66cb1237 (ColorFormat::ARGB) on the transparent sprite, and
# grom358/hqx src/ at b0f4dca with its own hqxInit on the opaque one (hqx ignores alpha).
_REFERENCE_DIGESTS = [
    ("xbrz", 2, "f5ca31c8f909e52d"),
    ("xbrz", 3, "a28a5e8517720774"),
    ("xbrz", 4, "32a0d37d79a13f4e"),
    ("xbrz", 5, "f33dc7da7afe54af"),
    ("xbrz", 6, "531495453f66a163"),
    ("hqx", 2, "262aeac9c3ee642b"),
    ("hqx", 3, "f7e1efd0e7721973"),
    ("hqx", 4, "deae21cb7d745213"),
]
_PORT_SCALES = [("xbrz", factor) for factor in range(2, 7)] + [("hqx", factor) for factor in range(2, 5)]


def _sprite(opaque: bool) -> np.ndarray:
    colors = dict(_PALETTE)
    if opaque:
        colors["."] = _BACKDROP
    return np.array([[colors[cell] for cell in row] for row in _SPRITE], dtype=np.float32) / np.float32(255.0)


def _bytes(frame: np.ndarray) -> np.ndarray:
    return np.rint(frame * 255.0).astype(np.uint8)


def _isolated(color: tuple[float, float, float, float] = _WHITE, field=_BLACK) -> np.ndarray:
    frame = _fill(3, 3, field)
    frame[1, 1] = color
    return frame


def _outside(out: np.ndarray, factor: int) -> np.ndarray:
    """Pixels outside the center source pixel's block."""
    keep = np.ones(out.shape[:2], dtype=bool)
    keep[factor : 2 * factor, factor : 2 * factor] = False
    return out[keep]


@pytest.mark.parametrize(("algorithm_id", "factor", "digest"), _REFERENCE_DIGESTS)
def test_xbrz_and_hqx_match_the_reference_bytes(algorithm_id: str, factor: int, digest: str) -> None:
    frame = _sprite(opaque=algorithm_id == "hqx")
    out = _up(algorithm_id, [frame], float(factor))[0]
    assert out.shape == (frame.shape[0] * factor, frame.shape[1] * factor, 4)
    assert hashlib.sha256(_bytes(out).tobytes()).hexdigest()[:16] == digest


@pytest.mark.parametrize(("algorithm_id", "factor"), _PORT_SCALES)
def test_xbrz_and_hqx_keep_solid_frames_and_handle_thin_ones(algorithm_id: str, factor: int) -> None:
    solid = _fill(4, 5, _SOLID)
    assert np.all(_up(algorithm_id, [solid], float(factor))[0] == np.array(_SOLID, dtype=np.float32))

    sprite = _sprite(opaque=False)
    frames = [sprite[:1, :1], sprite[2:3, 1:8], sprite[1:6, 2:3], sprite[1:8, 2:11]]
    scaled = _up(algorithm_id, frames, float(factor))
    for frame, out in zip(frames, scaled, strict=True):
        assert out.shape == (frame.shape[0] * factor, frame.shape[1] * factor, 4)
        assert out.dtype == np.float32
        assert np.all((out >= 0.0) & (out <= 1.0))
    assert not np.array_equal(scaled[3], _nearest(frames[3], factor))


@pytest.mark.parametrize(("algorithm_id", "scale"), [("xbrz", 7.0), ("xbrz", 1.5), ("hqx", 5.0), ("hqx", 6.0)])
def test_xbrz_and_hqx_refuse_other_scales(algorithm_id: str, scale: float) -> None:
    with pytest.raises(AlgorithmError, match=algorithm_id):
        _up(algorithm_id, [_fill(2, 2, _RED)], scale)


def test_xbrz_rounds_an_isolated_pixel() -> None:
    # Every corner of the dot is BLEND_NORMAL and blocks its neighbors' line blends,
    # so blendCorner keeps 79/100 of white at 2x and 55/100 in the 3x corners.
    out = _bytes(_up("xbrz", [_isolated()], 2.0)[0])
    assert np.all(out[2:4, 2:4] == (201, 201, 201, 255))
    assert np.all(_outside(out, 2) == (0, 0, 0, 255))

    out = _bytes(_up("xbrz", [_isolated()], 3.0)[0])
    assert out[3:6, 3:6, 0].tolist() == [[140, 255, 140], [255, 255, 255], [140, 255, 140]]
    assert np.all(_outside(out, 3) == (0, 0, 0, 255))


def test_xbrz_blends_into_transparency_without_darkening() -> None:
    # gradientARGB weights color by alpha: the corners fade out but stay white.
    out = _bytes(_up("xbrz", [_isolated(_WHITE, (0.0, 0.0, 0.0, 0.0))], 2.0)[0])
    assert np.all(out[2:4, 2:4] == (255, 255, 255, 201))
    assert np.all(_outside(out, 2)[:, 3] == 0)


@pytest.mark.parametrize(
    ("factor", "block"),
    [
        # case 255, Diff(w4, w2) false: PIXEL00_100 = Interp10(w5, w4, w2) = 14/16 white.
        (2, [[223, 223], [223, 223]]),
        # PIXEL00_2 = Interp2(w5, w4, w2) = 2/4 white in the corners, PIXEL01_C elsewhere.
        (3, [[127, 255, 127], [255, 255, 255], [127, 255, 127]]),
        # PIXEL00_20 = Interp2 in the corners, PIXELrc_0 elsewhere.
        (4, [[127, 255, 255, 127], [255, 255, 255, 255], [255, 255, 255, 255], [127, 255, 255, 127]]),
    ],
)
def test_hqx_isolated_pixel_follows_case_255(factor: int, block: list[list[int]]) -> None:
    out = _bytes(_up("hqx", [_isolated()], float(factor))[0])
    center = out[factor : 2 * factor, factor : 2 * factor]
    assert center[..., 0].tolist() == block
    assert np.all(center[..., :3] == center[..., :1])
    assert np.all(center[..., 3] == 255)
    assert np.all(_outside(out, factor) == (0, 0, 0, 255))


def test_hqx_open_gates_keep_corners_sharp() -> None:
    # Still pattern 255, but w2 is red and w4 blue. Diff(w4, w2), Diff(w2, w6) and
    # Diff(w8, w4) hold, so those corners are PIXELrc_0. w6 and w8 match: PIXEL11_100.
    frame = _isolated()
    frame[0, 1] = _RED
    frame[1, 0] = (0.0, 0.0, 1.0, 1.0)
    out = _bytes(_up("hqx", [frame], 2.0)[0])
    assert out[2:4, 2:4].tolist() == [[[255] * 4, [255] * 4], [[255] * 4, [223, 223, 223, 255]]]


def test_hqx_transparent_neighbors_do_not_darken_an_edge() -> None:
    # The C code mixes the black of transparent pixels in (223 gray). Alpha-weighted
    # mixing fades only alpha.
    out = _bytes(_up("hqx", [_isolated(_WHITE, (0.0, 0.0, 0.0, 0.0))], 2.0)[0])
    assert np.all(out[2:4, 2:4] == (255, 255, 255, 223))
    assert np.all(_outside(out, 2)[:, 3] == 0)


@pytest.mark.parametrize("factor", [2, 3, 4])
def test_hqx_commutes_with_rotation_and_mirroring(factor: int) -> None:
    # Only a quadrant of each table is stored; the rest is rotated, so check the turn.
    frame = _sprite(opaque=True)
    out = _up("hqx", [frame], float(factor))[0]
    turned = _up("hqx", [np.ascontiguousarray(np.rot90(frame))], float(factor))[0]
    assert np.array_equal(turned, np.rot90(out))
    mirrored = _up("hqx", [np.ascontiguousarray(frame.transpose(1, 0, 2))], float(factor))[0]
    assert np.array_equal(mirrored, out.transpose(1, 0, 2))


def test_xbrz_and_hqx_license_records_match_their_specs() -> None:
    for algorithm_id in ("xbrz", "hqx"):
        record = LICENSES[algorithm_id]
        assert record.spdx == get_algorithm(algorithm_id).spec.license
        assert record.redistribution == "private-use"


def test_integer_nearest_repeats_blocks_and_alpha_and_rejects_a_partial_factor() -> None:
    frame = np.array(
        [
            [[1.0, 0.0, 0.0, 0.25], [0.0, 1.0, 0.0, 0.5]],
            [[0.0, 0.0, 1.0, 0.75], [1.0, 1.0, 0.0, 1.0]],
        ],
        dtype=np.float32,
    )
    out = _up("integer-nearest", [frame], 3.0, (6, 6))[0]
    assert out.shape == (6, 6, 4)
    assert np.array_equal(out[0:3, 0:3], np.broadcast_to(frame[0, 0], (3, 3, 4)))
    assert np.array_equal(out[0:3, 3:6], np.broadcast_to(frame[0, 1], (3, 3, 4)))
    assert np.array_equal(out[3:6, 0:3], np.broadcast_to(frame[1, 0], (3, 3, 4)))
    assert np.array_equal(out[3:6, 3:6], np.broadcast_to(frame[1, 1], (3, 3, 4)))

    with pytest.raises(AlgorithmError, match="integer-nearest"):
        _up("integer-nearest", [frame], 2.5, (5, 5))
    with pytest.raises(AlgorithmError, match="integer-nearest"):
        _up("integer-nearest", [frame], 0.5, (1, 1))


def test_empty_frame_list_stays_empty() -> None:
    assert _up("scale2x", [], 2.0, (4, 4)) == []


def test_looks_like_pixel_art_blocks_and_ramp() -> None:
    blocks = np.zeros((8, 8, 4), dtype=np.float32)
    blocks[0:4, 0:4] = (1.0, 0.0, 0.0, 1.0)
    blocks[0:4, 4:8] = (0.0, 1.0, 0.0, 1.0)
    blocks[4:8, 0:4] = (0.0, 0.0, 1.0, 1.0)
    blocks[4:8, 4:8] = (1.0, 1.0, 0.0, 0.5)
    assert looks_like_pixel_art(blocks) is True

    ramp = np.zeros((8, 8, 4), dtype=np.float32)
    for column in range(8):
        ramp[:, column, 0] = column / 7.0
        ramp[:, column, 3] = 1.0
    assert looks_like_pixel_art(ramp) is False


@pytest.mark.parametrize(("algorithm_id", "factor"), [("xbrz", 3), ("hqx", 4)])
def test_xbrz_and_hqx_scale_a_transparent_gif(tmp_path, algorithm_id: str, factor: int) -> None:
    from middleware.src.services.media.subtabs import resample
    from PIL import Image

    source = tmp_path / "sprite.gif"
    output = tmp_path / "sprite-up.gif"
    first = _bytes(_sprite(opaque=False))
    second = first.copy()
    second[1:3, 1:3] = 0
    images = [Image.fromarray(frame, "RGBA") for frame in (first, second)]
    images[0].save(source, format="GIF", save_all=True, append_images=images[1:], duration=[30, 90], loop=0, disposal=2)
    for image in images:
        image.close()

    result = resample(
        {"input_path": str(source), "output_path": str(output), "factor": factor, "algorithm": algorithm_id}
    )
    assert result["success"] is True
    assert (result["width"], result["height"]) == (14 * factor, 12 * factor)
    with Image.open(output) as gif:
        assert gif.n_frames == 2
        assert gif.size == (14 * factor, 12 * factor)
        durations = []
        for index in range(2):
            gif.seek(index)
            durations.append(gif.info.get("duration"))
            rgba = gif.convert("RGBA")
            assert rgba.getpixel((0, 0))[3] == 0
            # Center of the white pixel at row 7, column 7: all its neighbors are opaque.
            assert rgba.getpixel((int(7.5 * factor), int(7.5 * factor)))[3] == 255
        assert durations == [30, 90]


def test_xbrz_still_path_matches_the_backend(tmp_path) -> None:
    from middleware.src.services.media.subtabs import resample
    from PIL import Image

    source = tmp_path / "sprite.png"
    output = tmp_path / "sprite-up.png"
    frame = _sprite(opaque=False)
    Image.fromarray(_bytes(frame), "RGBA").save(source)
    result = resample({"input_path": str(source), "output_path": str(output), "factor": 5, "algorithm": "xbrz"})
    assert result["success"] is True
    with Image.open(output) as written:
        assert np.array_equal(np.asarray(written.convert("RGBA")), _bytes(_up("xbrz", [frame], 5.0)[0]))
