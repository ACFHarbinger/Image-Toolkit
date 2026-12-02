"""G1-B classical scalers: FSR1 EASU+RCAS, NEDI, and guided-filter detail."""

from __future__ import annotations

import math
from fractions import Fraction

import numpy as np
import pytest
from middleware.src.services.media.gif_upscale.base import AlgorithmError
from middleware.src.services.media.gif_upscale.classical import fsr1
from middleware.src.services.media.gif_upscale.io import decode_gif
from middleware.src.services.media.gif_upscale.licenses import REPO_LICENSE
from middleware.src.services.media.gif_upscale.registry import get_algorithm, list_algorithms
from middleware.src.services.media.subtabs import resample
from PIL import Image

_IDS = ("fsr1-easu", "nedi", "guided-detail")


def _luma(frame: np.ndarray) -> np.ndarray:
    return 0.2126 * frame[..., 0] + 0.7152 * frame[..., 1] + 0.0722 * frame[..., 2]


def _constant(height: int, width: int, value: float) -> np.ndarray:
    frame = np.full((height, width, 4), value, dtype=np.float32)
    frame[..., 3] = 1.0
    return frame


def _run(algorithm_id: str, frames: list[np.ndarray], scale: float, size: tuple[int, int]) -> list[np.ndarray]:
    return get_algorithm(algorithm_id).upscale(frames, scale, {"size": size})


def test_g1b_algorithms_register_with_the_classical_contract() -> None:
    rows = {row["id"]: row for row in list_algorithms()}
    for algorithm_id in _IDS:
        row = rows[algorithm_id]
        assert row["family"] == "classical"
        assert row["content"] == "any"
        assert row["kind"] == "classical"
        assert row["needs_gpu"] is False
        assert row["vram_mb_estimate"] == 0
        assert row["license"] == REPO_LICENSE
        assert row["weights_sha256"] is None
        assert row["available"] is True
        assert row["reason"] == ""
    assert rows["fsr1-easu"]["supports_scale"] == []
    assert rows["fsr1-easu"]["supports_downscale"] is False
    assert rows["nedi"]["supports_scale"] == [2.0]
    assert rows["nedi"]["supports_downscale"] is False
    assert rows["guided-detail"]["supports_scale"] == []
    assert rows["guided-detail"]["supports_downscale"] is True


def test_fsr1_constant_stays_constant_and_step_beats_bilinear() -> None:
    frames = [_constant(4, 6, 0.3), _constant(4, 6, 0.3)]
    frames[1][..., :3] = 0.8
    out = _run("fsr1-easu", frames, 2.0, (12, 8))
    assert len(out) == 2
    assert out[0].shape == (8, 12, 4)
    assert out[0].dtype == np.float32
    assert np.allclose(out[0], frames[0][0, 0], atol=1e-5)
    assert np.allclose(out[1][..., :3], 0.8, atol=1e-5)
    assert np.allclose(out[1][..., 3], 1.0, atol=1e-5)

    source = _constant(8, 8, 0.0)
    source[:, 4:, :3] = 1.0
    scaled = _run("fsr1-easu", [source], 2.0, (16, 16))[0]
    bilinear = _run("bilinear", [source], 2.0, (16, 16))[0]
    assert scaled.shape == (16, 16, 4)
    fsr_row = _luma(scaled)[scaled.shape[0] // 2]
    bilinear_row = _luma(bilinear)[bilinear.shape[0] // 2]
    assert float(np.abs(np.diff(fsr_row)).max()) > float(np.abs(np.diff(bilinear_row)).max()) + 0.1
    assert float(fsr_row.min()) >= 0.0
    assert float(fsr_row.max()) <= 1.0


def test_fsr1_diagonal_edge_is_sharper_than_bilinear() -> None:
    n = 12
    yy, xx = np.mgrid[0:n, 0:n]
    source = _constant(n, n, 0.1)
    source[(xx + yy) >= n, :3] = 0.9
    scaled = _luma(_run("fsr1-easu", [source], 2.0, (2 * n, 2 * n))[0])
    bilinear = _luma(_run("bilinear", [source], 2.0, (2 * n, 2 * n))[0])
    fsr_mid = int(np.sum((scaled > 0.2) & (scaled < 0.8)))
    bilinear_mid = int(np.sum((bilinear > 0.2) & (bilinear < 0.8)))
    assert 0 < fsr_mid < 0.6 * bilinear_mid


@pytest.mark.parametrize(("size", "scale"), [((12, 12), 1.5), ((24, 24), 3.0), ((19, 8), 2.375)])
def test_fsr1_takes_any_upscale_factor(size: tuple[int, int], scale: float) -> None:
    source = _constant(8, 8, 0.35)
    out = _run("fsr1-easu", [source], scale, size)[0]
    assert out.shape == (size[1], size[0], 4)
    assert np.allclose(out, source[0, 0], atol=1e-5)
    edge = _constant(8, 8, 0.1)
    edge[:, 3:, :3] = 0.7
    stepped = _run("fsr1-easu", [edge], scale, size)[0]
    assert float(stepped.min()) >= 0.0
    assert float(stepped.max()) <= 1.0


def test_fsr1_refuses_downscale() -> None:
    frame = _constant(8, 8, 0.2)
    with pytest.raises(AlgorithmError, match="does not downscale"):
        _run("fsr1-easu", [frame], 0.5, (4, 4))
    with pytest.raises(AlgorithmError, match="does not downscale"):
        _run("fsr1-easu", [frame], 2.0, (16, 6))


def test_fsr1_does_not_bleed_a_transparent_pixel_color() -> None:
    source = _constant(6, 6, 0.0)
    source[..., 0] = 1.0
    source[:, 3:, 3] = 0.0
    source[:, 3:, 1] = 1.0  # green under zero alpha must not show
    out = _run("fsr1-easu", [source], 2.0, (12, 12))[0]
    visible = out[..., 3] > 0.0
    assert np.any(visible & (out[..., 3] < 1.0))
    assert np.allclose(out[visible][:, 1], 0.0, atol=1e-6)
    assert np.allclose(out[visible][:, 0], 1.0, atol=1e-5)


# Line-by-line ports of FsrEasuF / FsrRcasF (ffx_fsr1.h v1.20210629) with exact
# rcp and rsqrt and clamp-to-edge reads, one output pixel at a time.
_TAPS = {
    "b": (0, -1),
    "c": (1, -1),
    "e": (-1, 0),
    "f": (0, 0),
    "g": (1, 0),
    "h": (2, 0),
    "i": (-1, 1),
    "j": (0, 1),
    "k": (1, 1),
    "l": (2, 1),
    "n": (0, 2),
    "o": (1, 2),
}


def _fetch(image: np.ndarray, x: int, y: int) -> np.ndarray:
    height, width = image.shape[:2]
    return image[min(max(y, 0), height - 1), min(max(x, 0), width - 1)].astype(np.float64)


def _luma2(color: np.ndarray) -> float:
    return float(0.5 * color[2] + (0.5 * color[0] + color[1]))


def _easu_set(direction: list[float], w: float, la: float, lb: float, lc: float, ld: float, le: float) -> float:
    """FsrEasuSetF; returns the length it adds. rcp(0) times a zero diff is 0 in the shader."""
    added = 0.0
    for axis, (before, center, after) in enumerate(((lb, lc, ld), (la, lc, le))):
        peak = max(abs(after - center), abs(center - before))
        diff = after - before
        direction[axis] += diff * w
        ratio = min(1.0, abs(diff) / peak) if peak > 0.0 else 0.0
        added += ratio * ratio * w
    return added


def _easu_pixel(image: np.ndarray, ix: int, iy: int, out_w: int, out_h: int) -> np.ndarray:
    height, width = image.shape[:2]
    # Exact pp = ip * con0.xy + con0.zw; float rounding would move samples that land on a source center.
    ppx = Fraction(ix) * Fraction(width, out_w) + (Fraction(width, 2 * out_w) - Fraction(1, 2))
    ppy = Fraction(iy) * Fraction(height, out_h) + (Fraction(height, 2 * out_h) - Fraction(1, 2))
    fx, fy = math.floor(ppx), math.floor(ppy)
    ppx, ppy = float(ppx - fx), float(ppy - fy)
    tap = {name: _fetch(image, fx + dx, fy + dy) for name, (dx, dy) in _TAPS.items()}
    lum = {name: _luma2(color) for name, color in tap.items()}
    direction = [0.0, 0.0]
    length = _easu_set(direction, (1 - ppx) * (1 - ppy), lum["b"], lum["e"], lum["f"], lum["g"], lum["j"])
    length += _easu_set(direction, ppx * (1 - ppy), lum["c"], lum["f"], lum["g"], lum["h"], lum["k"])
    length += _easu_set(direction, (1 - ppx) * ppy, lum["f"], lum["i"], lum["j"], lum["k"], lum["n"])
    length += _easu_set(direction, ppx * ppy, lum["g"], lum["j"], lum["k"], lum["l"], lum["o"])
    dir_r = direction[0] ** 2 + direction[1] ** 2
    zero = dir_r < 1.0 / 32768.0
    dir_r = 1.0 if zero else 1.0 / math.sqrt(dir_r)
    dir_x = (1.0 if zero else direction[0]) * dir_r
    dir_y = direction[1] * dir_r
    length = (length * 0.5) ** 2
    stretch = (dir_x * dir_x + dir_y * dir_y) / max(abs(dir_x), abs(dir_y))
    len_x = 1.0 + (stretch - 1.0) * length
    len_y = 1.0 - 0.5 * length
    lob = 0.5 + ((1.0 / 4.0 - 0.04) - 0.5) * length
    clp = 1.0 / lob
    acc = np.zeros(image.shape[2])
    total = 0.0
    for name, (ox, oy) in _TAPS.items():
        off_x, off_y = ox - ppx, oy - ppy
        vx = (off_x * dir_x + off_y * dir_y) * len_x
        vy = (off_x * -dir_y + off_y * dir_x) * len_y
        d2 = min(vx * vx + vy * vy, clp)
        w_b = 25.0 / 16.0 * (2.0 / 5.0 * d2 - 1.0) ** 2 - (25.0 / 16.0 - 1.0)
        weight = w_b * (lob * d2 - 1.0) ** 2
        acc += tap[name] * weight
        total += weight
    quad = np.stack([tap["f"], tap["g"], tap["j"], tap["k"]])
    return np.minimum(quad.max(axis=0), np.maximum(quad.min(axis=0), acc / total))


def _rcas_pixel(image: np.ndarray, x: int, y: int) -> np.ndarray:
    """Sharpness 0 stops, no FSR_RCAS_DENOISE. A zero divisor's side cannot clip."""
    b, d, e = _fetch(image, x, y - 1), _fetch(image, x - 1, y), _fetch(image, x, y)
    f, h = _fetch(image, x + 1, y), _fetch(image, x, y + 1)
    ring = np.stack([b, d, f, h])
    mn4, mx4 = ring.min(axis=0), ring.max(axis=0)
    lobes = []
    for channel in range(3):
        hit_min = min(mn4[channel], e[channel]) / (4.0 * mx4[channel]) if mx4[channel] > 0.0 else math.inf
        peak = 4.0 * mn4[channel] - 4.0
        hit_max = (1.0 - max(mx4[channel], e[channel])) / peak if peak < 0.0 else -math.inf
        lobes.append(max(-hit_min, hit_max))
    lobe = max(-(0.25 - 1.0 / 16.0), min(max(lobes), 0.0))
    return (lobe * (b + d + h + f) + e) / (4.0 * lobe + 1.0)


def _reference_sources() -> list[np.ndarray]:
    rng = np.random.default_rng(7)
    noise = rng.random((5, 6, 4)).astype(np.float32)
    noise[..., 3] = 1.0
    yy, xx = np.mgrid[0:6, 0:7]
    diagonal = _constant(6, 7, 0.15)
    diagonal[(2 * xx + yy) >= 8, :3] = 0.85
    diagonal[..., :3] += (0.05 * rng.random((6, 7, 3))).astype(np.float32)
    return [noise, diagonal]


@pytest.mark.parametrize("size", [(13, 11), (9, 8), (21, 18)])
def test_easu_matches_a_scalar_port_of_the_shader(size: tuple[int, int]) -> None:
    out_w, out_h = size
    for source in _reference_sources():
        got = fsr1._easu(source, out_w, out_h)
        want = np.array([[_easu_pixel(source, ix, iy, out_w, out_h) for ix in range(out_w)] for iy in range(out_h)])
        assert np.allclose(got, want, atol=2e-5)


def test_rcas_matches_a_scalar_port_of_the_shader() -> None:
    rng = np.random.default_rng(3)
    image = rng.random((7, 9, 3)).astype(np.float32)
    image[2:5, 2:5] = 0.5
    image[0] = 1.0
    image[-1] = 0.0
    want = np.array([[_rcas_pixel(image, x, y) for x in range(9)] for y in range(7)])
    assert np.allclose(fsr1._rcas(image), want, atol=1e-6)


def test_fsr1_runs_easu_then_rcas() -> None:
    source = _reference_sources()[1]
    out = _run("fsr1-easu", [source], 2.0, (14, 12))[0]
    easu = np.array([[_easu_pixel(source, ix, iy, 14, 12) for ix in range(14)] for iy in range(12)])
    want = np.array([[_rcas_pixel(easu, x, y) for x in range(14)] for y in range(12)])
    assert np.allclose(out[..., :3], np.clip(want[..., :3], 0.0, 1.0), atol=5e-5)
    assert np.allclose(out[..., 3], 1.0, atol=1e-6)


def test_nedi_constant_and_horizontal_edge() -> None:
    frame = _constant(5, 7, 1.0 / 3.0)
    out = _run("nedi", [frame, frame], 2.0, (14, 10))
    assert len(out) == 2
    assert out[0].shape == (10, 14, 4)
    assert out[0].dtype == np.float32
    assert np.allclose(out[0], frame[0, 0], atol=1e-5)
    assert np.allclose(out[1], frame[0, 0], atol=1e-5)

    height, width = 8, 8
    src = np.zeros((height, width, 4), dtype=np.float32)
    ramp = np.linspace(0.05, 0.25, width, dtype=np.float32)
    src[..., :3] = ramp[None, :, None]
    mid = height // 2
    src[mid:, :, :3] += 0.6
    src[..., 3] = 1.0
    scaled = _run("nedi", [src], 2.0, (width * 2, height * 2))[0]
    level = _luma(scaled)
    out_h = height * 2
    sy = (np.arange(out_h) + 0.5) * (height / out_h) - 0.5
    above_rows = np.flatnonzero((sy >= mid - 1) & (sy < mid - 0.5))
    below_rows = np.flatnonzero((sy >= mid - 0.5) & (sy < mid))
    assert above_rows.size == 1
    assert below_rows.size == 1
    ox = np.arange(width * 2)
    sx = (ox + 0.5) * (width / (width * 2)) - 0.5
    x0 = np.floor(sx).astype(int)
    valid = (x0 >= 1) & (x0 + 1 < width)
    x0v = x0[valid]
    above = level[above_rows[0], valid]
    below = level[below_rows[0], valid]
    vertical_above = src[mid - 1, x0v, 0]
    vertical_below = src[mid, x0v, 0]
    # Diagonal pair crosses the edge and shifts a column, which a horizontal edge must not copy.
    smear_above = 0.5 * (src[mid - 1, x0v - 1, 0] + src[mid, x0v + 1, 0])
    smear_below = 0.5 * (src[mid, x0v - 1, 0] + src[mid - 1, x0v + 1, 0])
    assert np.mean(np.abs(above - vertical_above)) < np.mean(np.abs(smear_above - vertical_above))
    assert np.mean(np.abs(below - vertical_below)) < np.mean(np.abs(smear_below - vertical_below))


def test_nedi_refuses_a_scale_other_than_two() -> None:
    frame = _constant(8, 8, 0.2)
    with pytest.raises(AlgorithmError, match="does not downscale"):
        _run("nedi", [frame], 0.5, (4, 4))
    with pytest.raises(AlgorithmError, match="supports scales"):
        _run("nedi", [frame], 4.0, (32, 32))


def test_guided_detail_keeps_flats_and_edge_contrast() -> None:
    constant = _constant(8, 8, 0.25)
    for size, scale in (((4, 4), 0.5), ((8, 8), 1.0), ((12, 10), 1.5), ((16, 16), 2.0)):
        out = _run("guided-detail", [constant], scale, size)
        assert len(out) == 1
        assert out[0].shape == (size[1], size[0], 4)
        assert out[0].dtype == np.float32
        assert np.allclose(out[0][..., :3], 0.25, atol=1e-5)
        assert np.allclose(out[0][..., 3], 1.0, atol=1e-5)

    src = _constant(12, 12, 0.4)
    src[:, 6, :3] = 1.0
    out = _run("guided-detail", [src], 2.0, (24, 24))[0]
    bilinear = _run("bilinear", [src], 2.0, (24, 24))[0]
    assert np.allclose(out[:, :8, :3], 0.4, atol=1e-5)
    assert np.allclose(out[:, -8:, :3], 0.4, atol=1e-5)
    out_row = _luma(out)[out.shape[0] // 2]
    bilinear_row = _luma(bilinear)[bilinear.shape[0] // 2]
    out_contrast = float(out_row.max() - out_row.min())
    bilinear_contrast = float(bilinear_row.max() - bilinear_row.min())
    assert out_contrast + 1e-5 >= bilinear_contrast


def test_guided_detail_refuses_a_non_positive_target() -> None:
    frame = _constant(4, 4, 0.2)
    with pytest.raises(AlgorithmError, match="target size must be positive"):
        _run("guided-detail", [frame], 1.0, (0, 4))
    assert _run("guided-detail", [], 2.0, (8, 8)) == []


@pytest.mark.parametrize("factor", [1.5, 3])
def test_fsr1_writes_a_transparent_gif_at_a_non_two_factor(tmp_path, factor: float) -> None:
    source = tmp_path / "sprite.gif"
    frames = []
    for shade in (60, 200):
        frame = Image.new("RGBA", (6, 4), (0, 0, 0, 0))
        for x in range(1, 5):
            for y in range(1, 3):
                frame.putpixel((x, y), (shade, 255 - shade, 90, 255))
        frames.append(frame)
    frames[0].save(source, format="GIF", save_all=True, append_images=frames[1:], duration=[40, 70], loop=0, disposal=2)
    output = tmp_path / "sprite-fsr1.gif"
    result = resample(
        {
            "input_path": str(source),
            "output_path": str(output),
            "mode": "factor",
            "factor": factor,
            "algorithm": "fsr1-easu",
        }
    )
    assert result["success"] is True, result["message"]
    size = (round(6 * factor), round(4 * factor))
    assert (result["width"], result["height"]) == size
    clip = decode_gif(str(output))
    assert len(clip.frames) == 2
    assert clip.frames[0].shape == (size[1], size[0], 4)
    assert int(clip.frames[0][0, 0, 3]) == 0
    assert int(clip.frames[0][size[1] // 2, size[0] // 2, 3]) == 255
