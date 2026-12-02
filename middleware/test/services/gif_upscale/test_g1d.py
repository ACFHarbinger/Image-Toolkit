"""Area, linear-light, and SSIM GIF downscalers."""

from __future__ import annotations

import struct

import numpy as np
import pytest
from middleware.src.services.media.gif_upscale import encode, pipeline
from middleware.src.services.media.gif_upscale.base import AlgorithmError
from middleware.src.services.media.gif_upscale.encode import _encode_lzw_subblocks
from middleware.src.services.media.gif_upscale.io import decode_gif
from middleware.src.services.media.gif_upscale.licenses import REPO_LICENSE
from middleware.src.services.media.gif_upscale.parallel_decode import scan_gif
from middleware.src.services.media.gif_upscale.registry import get_algorithm, list_algorithms
from middleware.src.services.media.subtabs import resample
from PIL import Image

IDS = ("area", "linear-light", "ssim-downscale")


def run(algorithm_id: str, frames: list[np.ndarray], size: tuple[int, int], scale: float = 0.5):
    return get_algorithm(algorithm_id).upscale(frames, scale, {"size": size})


def test_downscalers_register_with_downscale_metadata() -> None:
    rows = {row["id"]: row for row in list_algorithms()}
    for algorithm_id in IDS:
        row = rows[algorithm_id]
        assert row["family"] == "downscale"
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


def test_area_averages_black_and_white_to_gray() -> None:
    frame = np.zeros((2, 2, 4), np.float32)
    frame[..., 3] = 1
    frame[0, 1, :3] = 1
    frame[1, 0, :3] = 1
    out = run("area", [frame], (1, 1))[0]
    assert out.shape == (1, 1, 4)
    assert out.dtype == np.float32
    assert np.allclose(out[0, 0, :3], 0.5, atol=1e-3)
    assert np.allclose(out[0, 0, 3], 1)


def test_area_fractional_coverage_is_a_box_mean() -> None:
    frame = np.zeros((1, 3, 4), np.float32)
    frame[..., 3] = 1
    frame[0, 2, :3] = 1
    out = run("area", [frame], (2, 1))[0]
    assert out.shape == (1, 2, 4)
    assert np.allclose(out[0, :, 0], [0.0, 2.0 / 3.0], atol=1e-5)


@pytest.mark.parametrize("algorithm_id", IDS)
@pytest.mark.parametrize("color", (0.0, 0.04045, 0.3, 1.0))
@pytest.mark.parametrize("alpha", (0.4, 1.0))
def test_constant_stays_constant(algorithm_id: str, color: float, alpha: float) -> None:
    frame = np.full((5, 7, 4), np.float32(color), np.float32)
    frame[..., 3] = np.float32(alpha)
    before = frame.copy()
    out = run(algorithm_id, [frame], (3, 2), scale=3.0)[0]
    assert np.array_equal(frame, before)
    assert out.shape == (2, 3, 4)
    expected = np.array([color, color, color, alpha], np.float32)
    assert np.allclose(out, expected, atol=1e-5, rtol=0)


def test_transparent_pixel_stays_clear_and_does_not_tint() -> None:
    mixed = np.zeros((1, 2, 4), np.float32)
    mixed[0, 0] = (1, 0, 0, 1)
    mixed[0, 1] = (0, 1, 0, 0)
    clear = np.zeros((2, 2, 4), np.float32)
    clear[..., 0] = 0.2
    clear[..., 1] = 0.8
    clear[..., 2] = 0.4
    for algorithm_id in IDS:
        mixed_out = run(algorithm_id, [mixed], (1, 1))[0]
        assert np.allclose(mixed_out[0, 0], (1, 0, 0, 0.5), atol=1e-5)
        clear_out = run(algorithm_id, [clear], (1, 1))[0]
        assert clear_out[0, 0, 3] == 0
        assert np.allclose(clear_out[0, 0, :3], 0)


def test_linear_light_ramp_differs_from_gamma_area() -> None:
    frame = np.zeros((1, 2, 4), np.float32)
    frame[..., 3] = 1
    frame[0, 1, :3] = 1
    area = run("area", [frame], (1, 1))[0]
    linear = run("linear-light", [frame], (1, 1))[0]
    assert np.allclose(area[0, 0, :3], 0.5, atol=1e-5)
    assert abs(float(linear[0, 0, 0]) - float(area[0, 0, 0])) > 1e-3
    assert np.allclose(linear[0, 0, 3], 1)


def test_ssim_stripes_deviate_from_gray_more_than_area() -> None:
    frame = np.zeros((8, 4, 4), np.float32)
    frame[..., 3] = 1
    frame[1::2, :, :3] = 1
    area = run("area", [frame], (4, 4))[0]
    ssim = run("ssim-downscale", [frame], (4, 4))[0]
    area_mad = float(np.mean(np.abs(area[..., :3] - 0.5)))
    ssim_mad = float(np.mean(np.abs(ssim[..., :3] - 0.5)))
    assert ssim.shape == (4, 4, 4)
    assert ssim_mad > area_mad
    assert np.allclose(ssim[..., 3], 1)


def test_ssim_clamps_every_channel() -> None:
    frame = np.zeros((8, 8, 4), np.float32)
    frame[..., 3] = 1
    frame[3:5, 3:5, :3] = 1
    out = run("ssim-downscale", [frame], (4, 4))[0]
    assert np.all(out >= 0.0)
    assert np.all(out <= 1.0)


@pytest.mark.parametrize("algorithm_id", IDS)
@pytest.mark.parametrize("size", [(8, 4), (4, 8), (8, 8)])
def test_growth_raises_and_does_not_call_pillow(monkeypatch, algorithm_id: str, size: tuple[int, int]) -> None:
    def fail_resize(*args, **kwargs):
        raise AssertionError("downscaler called Pillow")

    monkeypatch.setattr(Image.Image, "resize", fail_resize)
    frame = np.zeros((4, 4, 4), np.float32)
    frame[..., 3] = 1
    with pytest.raises(AlgorithmError, match=f"{algorithm_id} does not upscale"):
        run(algorithm_id, [frame], size)


def test_downscale_does_not_call_pillow(monkeypatch) -> None:
    def fail_resize(*args, **kwargs):
        raise AssertionError("downscaler called Pillow")

    monkeypatch.setattr(Image.Image, "resize", fail_resize)
    frame = np.full((4, 6, 4), 0.25, np.float32)
    frame[..., 3] = 1
    out = run("area", [frame, frame], (3, 2))
    assert len(out) == 2
    assert out[0].shape == (2, 3, 4)
    assert np.allclose(out[1][..., 0], 0.25, atol=1e-5)


_PALETTE = np.zeros((256, 3), np.uint8)
_PALETTE[1:5] = ((230, 40, 40), (40, 200, 60), (30, 60, 220), (245, 245, 245))


def _write_gif(path, width: int, height: int, frames: list, loop: int) -> None:
    """frames: (left, top, index_array, delay_cs). Disposal 1, palette index 0 transparent."""
    out = bytearray(b"GIF89a" + struct.pack("<HH", width, height) + bytes([0xF7, 0, 0]) + _PALETTE.tobytes())
    out += b"\x21\xff\x0bNETSCAPE2.0\x03\x01" + struct.pack("<H", loop) + b"\x00"
    for left, top, index, delay in frames:
        out += b"\x21\xf9\x04\x05" + struct.pack("<H", delay) + b"\x00\x00"
        out += b"\x2c" + struct.pack("<HHHH", left, top, index.shape[1], index.shape[0]) + b"\x00\x08"
        out += _encode_lzw_subblocks(np.ascontiguousarray(index, np.uint8)) + b"\x00"
    out += b"\x3b"
    path.write_bytes(bytes(out))


def _sprite_frames() -> list:
    """21x15 with a transparent left band, then two partial frames, one with see-through holes."""
    base = np.full((15, 21), 4, np.uint8)
    base[:, :4] = 0
    base[0, :] = 0
    base[5:12, 8:15] = 1
    patch = np.full((5, 7), 2, np.uint8)
    patch[1:4, 2:5] = 0  # holes: frame 0 shows through under disposal 1
    corner = np.full((7, 9), 3, np.uint8)
    return [(0, 0, base, 4), (5, 4, patch, 12), (12, 8, corner, 7)]


def _route(monkeypatch, stream: bool) -> list[str]:
    """Force the streaming writer when asked, and record that it really ran."""
    if stream:
        monkeypatch.setattr(encode, "STREAM_RGBA_BYTES", 1)
    calls: list[str] = []
    real = pipeline._resample_gif_stream

    def spy(input_path, *args, **kwargs):
        calls.append(input_path)
        return real(input_path, *args, **kwargs)

    monkeypatch.setattr(pipeline, "_resample_gif_stream", spy)
    return calls


def _resample_gif(tmp_path, source, algorithm_id: str, factor: float) -> tuple[dict, object]:
    output = tmp_path / f"{source.stem}-{algorithm_id}-{factor}.gif"
    result = resample(
        {
            "input_path": str(source),
            "output_path": str(output),
            "mode": "factor",
            "factor": factor,
            "algorithm": algorithm_id,
            "workers": 1,
            "quality": "balanced",
            "palette_mode": "mediancut",
        }
    )
    return result, output


@pytest.mark.parametrize("stream", [False, True], ids=["in-memory", "stream"])
@pytest.mark.parametrize("algorithm_id", IDS)
def test_gif_cases_through_the_pipeline(tmp_path, monkeypatch, algorithm_id: str, stream: bool) -> None:
    """Transparency, partial frames under disposal 1, variable durations, loop, odd size, 1 frame."""
    streamed = _route(monkeypatch, stream)
    animated, single = tmp_path / "animated.gif", tmp_path / "single.gif"
    frames = _sprite_frames()
    _write_gif(animated, 21, 15, frames, loop=3)
    _write_gif(single, 21, 15, frames[:1], loop=0)
    _info, records = scan_gif(str(animated))
    assert [(r.width, r.height) for r in records] == [(21, 15), (7, 5), (9, 7)]
    for source, durations, loop in ((animated, [40, 120, 70], 3), (single, [40], 0)):
        result, output = _resample_gif(tmp_path, source, algorithm_id, 0.5)
        assert result["success"] is True, result["message"]
        assert bool(streamed) == stream
        streamed.clear()
        assert (result["width"], result["height"]) == (10, 8)
        assert result["path"]["kernel"] == algorithm_id  # no silent Lanczos
        original, written = decode_gif(str(source)), decode_gif(str(output))
        assert written.durations == durations
        assert written.loop == loop
        expected = get_algorithm(algorithm_id).upscale(
            [frame.astype(np.float32) / 255.0 for frame in original.frames], 0.5, {"size": (10, 8)}
        )
        for index, (want, got) in enumerate(zip(expected, written.frames, strict=True)):
            assert got.shape == (8, 10, 4)
            solid, clear = want[..., 3] >= 0.51, want[..., 3] <= 0.49
            assert clear[:, 0].all() and solid.any(), "the fixture lost its transparent band"
            assert np.all(got[..., 3][solid] == 255), f"frame {index}: visible pixel became transparent"
            assert np.all(got[..., 3][clear] == 0), f"frame {index}: transparent pixel became visible"
            error = np.abs(got[..., :3][solid] / 255.0 - want[..., :3][solid])
            assert float(error.mean()) <= 8 / 255 and float(error.max()) <= 48 / 255, (index, error.max() * 255)


@pytest.mark.parametrize("stream", [False, True], ids=["in-memory", "stream"])
@pytest.mark.parametrize("algorithm_id", IDS)
def test_gif_upscale_request_is_refused_without_output(tmp_path, monkeypatch, algorithm_id: str, stream: bool) -> None:
    streamed = _route(monkeypatch, stream)
    source = tmp_path / "animated.gif"
    _write_gif(source, 21, 15, _sprite_frames(), loop=3)
    result, output = _resample_gif(tmp_path, source, algorithm_id, 2)
    assert bool(streamed) == stream
    assert result == {"success": False, "message": f"{algorithm_id} does not upscale."}
    assert not output.exists()
