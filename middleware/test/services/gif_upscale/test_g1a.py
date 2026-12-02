"""G1-A classical scalers: deringed Lanczos3, Catmull-Rom, sharper bicubic, EWA jinc."""

from __future__ import annotations

import numpy as np
import pytest
from middleware.src.services.media.gif_upscale.base import AlgorithmError
from middleware.src.services.media.gif_upscale.classical._resize import EWA_JINC_RADIUS, ewa_jinc_weight, jinc
from middleware.src.services.media.gif_upscale.io import decode_gif
from middleware.src.services.media.gif_upscale.licenses import REPO_LICENSE
from middleware.src.services.media.gif_upscale.registry import get_algorithm, list_algorithms
from middleware.src.services.media.subtabs import resample
from PIL import Image
from scipy.special import j1

_IDS = ("lanczos3-dering", "catmull-rom", "bicubic-sharper", "ewa-jinc")


def _run(algorithm_id: str, frames: list[np.ndarray], scale: float, size: tuple[int, int]) -> list[np.ndarray]:
    return get_algorithm(algorithm_id).upscale(frames, scale, {"size": size})


def _edge_slope(row: np.ndarray) -> float:
    """Trough-to-peak rise per pixel. C=0.75's ring makes this larger than Catmull-Rom."""
    dark = int(np.argmin(row))
    bright = int(np.argmax(row))
    run = abs(bright - dark)
    assert run > 0
    return float(row[bright] - row[dark]) / run


def test_registry_lists_the_four_classical_scalers() -> None:
    rows = {row["id"]: row for row in list_algorithms()}
    for algorithm_id in _IDS:
        row = rows[algorithm_id]
        assert row["family"] == "classical"
        assert row["content"] == "any"
        assert row["kind"] == "classical"
        assert row["supports_scale"] == []
        assert row["supports_downscale"] is True
        assert row["needs_gpu"] is False
        assert row["vram_mb_estimate"] == 0
        assert row["license"] == REPO_LICENSE
        assert row["weights_sha256"] is None
        assert row["available"] is True
        assert row["reason"] == ""


@pytest.mark.parametrize("algorithm_id", _IDS)
@pytest.mark.parametrize(("src", "dst"), [((5, 4), (9, 7)), ((8, 6), (3, 5))])
def test_constant_image_stays_constant(algorithm_id: str, src: tuple[int, int], dst: tuple[int, int]) -> None:
    height, width = src
    frame = np.full((height, width, 4), 0.2, dtype=np.float32)
    frame[..., 1] = 0.4
    frame[..., 2] = 0.7
    frame[..., 3] = 0.5
    untouched = frame.copy()
    out = _run(algorithm_id, [frame], dst[0] / width, dst)[0]
    assert out.shape == (dst[1], dst[0], 4)
    assert out.dtype == np.float32
    assert np.allclose(out[..., 0], 0.2, atol=1e-5)
    assert np.allclose(out[..., 1], 0.4, atol=1e-5)
    assert np.allclose(out[..., 2], 0.7, atol=1e-5)
    assert np.allclose(out[..., 3], 0.5, atol=1e-5)
    assert np.array_equal(frame, untouched)


@pytest.mark.parametrize("algorithm_id", _IDS)
def test_each_frame_stays_its_own_constant(algorithm_id: str) -> None:
    first = np.full((2, 3, 4), 0.25, dtype=np.float32)
    second = np.full((2, 3, 4), 0.75, dtype=np.float32)
    first[..., 3] = 1.0
    second[..., 3] = 0.5
    out = _run(algorithm_id, [first, second], 2.0, (5, 4))
    assert len(out) == 2
    assert np.allclose(out[0][..., 0], 0.25, atol=1e-5)
    assert np.allclose(out[0][..., 3], 1.0, atol=1e-5)
    assert np.allclose(out[1][..., 0], 0.75, atol=1e-5)
    assert np.allclose(out[1][..., 3], 0.5, atol=1e-5)


@pytest.mark.parametrize("algorithm_id", ("lanczos3-dering", "catmull-rom", "bicubic-sharper"))
def test_separable_scale_one_is_identity(algorithm_id: str) -> None:
    rng = np.random.default_rng(0)
    frame = rng.random((5, 6, 4), dtype=np.float64).astype(np.float32)
    frame[..., 3] = np.clip(frame[..., 3], 0.2, 1.0)
    out = _run(algorithm_id, [frame], 1.0, (6, 5))[0]
    assert np.allclose(out, frame, atol=1e-5)


def test_lanczos_vertical_step_stays_inside_the_unit_interval() -> None:
    frame = np.zeros((6, 8, 4), dtype=np.float32)
    frame[..., 3] = 1.0
    frame[:, 4:, :3] = 1.0
    out = _run("lanczos3-dering", [frame], 2.0, (16, 12))[0]
    assert out.shape == (12, 16, 4)
    assert float(out.min()) >= 0.0
    assert float(out.max()) <= 1.0
    edge = out[3, :, 0]
    assert float(edge.min()) < 0.05
    assert float(edge.max()) > 0.95
    assert np.any((edge > 0.05) & (edge < 0.95))


def test_catmull_rom_keeps_the_impulse_peak_at_the_center() -> None:
    frame = np.zeros((5, 5, 4), dtype=np.float32)
    frame[..., 3] = 1.0
    frame[2, 2, :3] = 1.0
    channel = _run("catmull-rom", [frame], 2.0, (10, 10))[0][..., 0]
    peak = float(channel.max())
    assert peak > 0.5
    assert np.allclose(channel[4:6, 4:6], peak, atol=1e-5)
    assert float(channel[0, 0]) < peak


def test_sharper_bicubic_step_is_steeper_than_catmull_rom() -> None:
    frame = np.zeros((4, 12, 4), dtype=np.float32)
    frame[..., 3] = 1.0
    frame[:, 6:, :3] = 1.0
    cat = _run("catmull-rom", [frame], 2.0, (24, 8))[0][2, :, 0]
    sharp = _run("bicubic-sharper", [frame], 2.0, (24, 8))[0][2, :, 0]
    assert float(sharp.max() - sharp.min()) > float(cat.max() - cat.min())
    assert _edge_slope(sharp) > _edge_slope(cat)


def test_ewa_checker_downscale_moves_toward_gray() -> None:
    frame = np.zeros((4, 4, 4), dtype=np.float32)
    frame[..., 3] = 1.0
    coords = np.arange(4)
    checker = ((coords[:, None] + coords[None, :]) % 2).astype(np.float32)
    frame[..., :3] = checker[..., None]
    channel = _run("ewa-jinc", [frame], 0.5, (2, 2))[0][..., 0]
    assert 0.2 < float(channel.mean()) < 0.8
    assert float(channel.min()) > 0.05
    assert float(channel.max()) < 0.95


def _scipy_jinc(x: float) -> float:
    return 1.0 if x == 0.0 else 2.0 * float(j1(np.pi * x)) / (np.pi * x)


def test_jinc_crosses_zero_at_the_bessel_zeros() -> None:
    # j1 zeros / pi. A sinc would cross at 1, 2 and 3.
    zeros = (1.2196698912665045, 2.2331305943815286, 3.2383154841662362)
    assert np.allclose(jinc(np.array(zeros)), 0.0, atol=1e-9)
    signs = np.sign(jinc(np.array([0.0, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5])))
    assert signs.tolist() == [1.0, 1.0, -1.0, -1.0, 1.0, 1.0, -1.0]
    assert float(jinc(np.array([1.0]))[0]) == pytest.approx(_scipy_jinc(1.0), abs=1e-12)
    assert abs(EWA_JINC_RADIUS - zeros[2]) < 1e-12


def test_ewa_weight_is_jinc_windowed_by_a_stretched_jinc() -> None:
    radii = np.array([0.0, 0.5, 1.0, np.sqrt(2.0), 2.0, 3.0, EWA_JINC_RADIUS, 3.5])
    stretch = 1.2196698912665045 / EWA_JINC_RADIUS
    expected = [_scipy_jinc(r) * _scipy_jinc(r * stretch) if r < EWA_JINC_RADIUS else 0.0 for r in radii]
    assert np.allclose(ewa_jinc_weight(radii), expected, atol=1e-12)


def test_ewa_spreads_an_impulse_by_the_radial_jinc_weights() -> None:
    size = 11
    center = size // 2
    frame = np.full((size, size, 4), 0.5, dtype=np.float32)
    frame[..., 3] = 1.0
    frame[center, center, :3] = 0.75
    # Scale 1 samples on pixel centers, and every disk below is fully inside the frame.
    channel = _run("ewa-jinc", [frame], 1.0, (size, size))[0][..., 0].astype(np.float64) - 0.5
    peak = channel[center, center]
    assert peak > 0.0
    for dy, dx in ((0, 1), (1, 0), (1, 1), (0, 2), (1, 2)):
        r = float(np.hypot(dy, dx))
        expected = _scipy_jinc(r) * _scipy_jinc(r * 1.2196698912665045 / EWA_JINC_RADIUS)
        assert channel[center + dy, center + dx] / peak == pytest.approx(expected, abs=2e-4)


@pytest.mark.parametrize("algorithm_id", _IDS)
def test_bad_input_raises_instead_of_falling_back(algorithm_id: str) -> None:
    frame = np.zeros((2, 2, 4), dtype=np.float32)
    frame[..., 3] = 1.0
    with pytest.raises(AlgorithmError, match="size"):
        get_algorithm(algorithm_id).upscale([frame], 2.0, {})
    with pytest.raises(AlgorithmError, match="size"):
        get_algorithm(algorithm_id).upscale([frame], 2.0, {"size": (0, 4)})
    with pytest.raises(AlgorithmError, match="scale"):
        get_algorithm(algorithm_id).upscale([frame], 0.0, {"size": (4, 4)})
    with pytest.raises(AlgorithmError, match="HxWx4"):
        get_algorithm(algorithm_id).upscale([np.zeros((2, 2, 3), dtype=np.float32)], 2.0, {"size": (4, 4)})
    broken = frame.copy()
    broken[0, 0, 0] = np.nan
    with pytest.raises(AlgorithmError, match="non-finite"):
        get_algorithm(algorithm_id).upscale([broken], 2.0, {"size": (4, 4)})
    assert _run(algorithm_id, [], 2.0, (4, 4)) == []


def test_pipeline_writes_each_algorithm_into_tmp_path(tmp_path) -> None:
    source = tmp_path / "ramp.gif"
    rgb = np.zeros((5, 6, 3), dtype=np.uint8)
    rgb[..., 0] = np.linspace(0, 200, 6, dtype=np.uint8)[None, :]
    rgb[..., 1] = np.linspace(30, 120, 5, dtype=np.uint8)[:, None]
    rgb[:, 3:, 2] = 255
    Image.fromarray(rgb, "RGB").save(source, format="GIF", duration=30, loop=1)
    frames = [frame.astype(np.float32) / 255.0 for frame in decode_gif(str(source)).frames]
    lanczos = _run("lanczos", frames, 2.0, (12, 10))[0]
    for algorithm_id in _IDS:
        output = tmp_path / f"{algorithm_id}.gif"
        result = resample(
            {
                "input_path": str(source),
                "output_path": str(output),
                "mode": "factor",
                "factor": 2,
                "algorithm": algorithm_id,
                "dither": "none",
                # The comparison is against the CPU backend; lanczos3-dering would take a GPU when one is free.
                "device": "cpu",
            }
        )
        assert result["success"] is True, result["message"]
        assert (result["width"], result["height"]) == (12, 10)
        with Image.open(output) as gif:
            assert gif.size == (12, 10)
            assert gif.n_frames == 1
            written = np.asarray(gif.convert("RGBA"), dtype=np.int16)
        direct = _run(algorithm_id, frames, 2.0, (12, 10))[0]
        expected = np.rint(np.clip(direct, 0.0, 1.0) * 255.0).astype(np.int16)
        # 120 output pixels fit the 256-color palette, so undithered output is exact.
        assert int(np.abs(written - expected).max()) <= 1, algorithm_id
        # Plain Lanczos differs by more than that, so a silent fallback would fail above.
        assert float(np.abs(direct - lanczos).max()) * 255.0 > 2.0, algorithm_id
