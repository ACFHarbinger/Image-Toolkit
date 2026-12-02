"""A5 (#1152): float error, decoded-GIF colour error and temporal stability, each reported on its own.

Small synthetic frames only. Float error is against the tap-and-mask reference in
test_lanczos_speed. The 1/255 tolerance is the balanced contract on visible pixels.
"""

from __future__ import annotations

import io
import struct

import numpy as np
import pytest
from middleware.src.services.media.gif_upscale import encode
from middleware.src.services.media.gif_upscale.encode import _encode_lzw_subblocks
from middleware.src.services.media.gif_upscale.io import decode_gif
from middleware.src.services.media.gif_upscale.parallel_decode import scan_gif
from middleware.src.services.media.gif_upscale.pipeline import resample_gif
from PIL import Image
from test_lanczos_speed import _LEVEL, _mask_reference, _upscale

QUALITIES = ("exact", "balanced", "fast")
# Explicit so a stored device setting (workers, mode, palette) cannot change what runs.
_PIPELINE = {
    "mode": "factor",
    "factor": 2,
    "algorithm": "lanczos3-dering",
    "quality": "balanced",
    "workers": 1,
    "palette_mode": "mediancut",
    "dering_strength": 1.0,
    "dither": "ordered",
    "device": "cpu",
}


def _float_errors(actual: np.ndarray, reference: np.ndarray) -> tuple[float, float]:
    """Max and RMS over visible RGB and all alpha. Hidden RGB is not an output."""
    visible = reference[..., 3] > 1e-6
    diff = np.concatenate(
        [
            np.abs(actual[..., :3][visible] - reference[..., :3][visible]).ravel(),
            np.abs(actual[..., 3] - reference[..., 3]).ravel(),
        ]
    ).astype(np.float64)
    return float(diff.max()), float(np.sqrt(np.mean(diff**2)))


def _noise(height: int, width: int, seed: int, alpha: float | None = 1.0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    frame = rng.random((height, width, 4)).astype(np.float32)
    if alpha is not None:
        frame[..., 3] = np.float32(alpha)
    return frame


def _sprite(height: int, width: int) -> np.ndarray:
    """Opaque flat-colour block inside a transparent border: transparent and opaque edges."""
    frame = np.zeros((height, width, 4), np.float32)
    frame[2:-2, 2:-2] = (0.9, 0.2, 0.1, 1.0)
    frame[3:-3, width // 2 :, :3] = (0.1, 0.8, 0.3)
    return frame


_FLOAT_CASES = {
    "opaque noise 16x12->32x24": (_noise(12, 16, 0), (32, 24)),
    "translucent noise 16x12->32x24": (_noise(12, 16, 1, alpha=None), (32, 24)),
    "sprite 11x9->22x18": (_sprite(9, 11), (22, 18)),
    "sprite 11x9->19x15": (_sprite(9, 11), (19, 15)),
    "noise 7x13->40x15 (anisotropic)": (_noise(13, 7, 2), (40, 15)),
    "noise 16x12->9x7 (down)": (_noise(12, 16, 3, alpha=0.6), (9, 7)),
}


def test_float_max_and_rms_per_quality_stay_within_one_level() -> None:
    paths: set[str] = set()
    for name, (frame, size) in _FLOAT_CASES.items():
        reference = _mask_reference(frame, *size)
        for quality in QUALITIES:
            actual, opts = _upscale(frame, size, {"quality": quality})
            worst, rms = _float_errors(actual, reference)
            paths.add(opts["_scale_path"])
            print(f"{name:34s} {quality:8s} {opts['_scale_path']:26s} max {worst:.3e} rms {rms:.3e}")
            assert np.isfinite(actual).all()
            assert float(actual.min()) >= 0.0 and float(actual.max()) <= 1.0
            assert worst <= _LEVEL, f"{name} {quality}: max {worst:.3e}"
            assert rms <= worst
            if quality == "exact":
                assert worst == 0.0, f"{name}: exact must be the reference bit for bit"
    # The tolerance has to be checked on the routes that are not the reference itself.
    assert {"cpu-sgemm-opencv", "cpu-sgemm-opencv-strength", "cpu-taps-mask-fallback"} <= paths


@pytest.mark.parametrize("edge", ["left", "right", "top", "bottom", "corner"])
@pytest.mark.parametrize("hidden_edge", [False, True], ids=["opaque", "transparent"])
@pytest.mark.parametrize("size", [(22, 18), (19, 15), (31, 13)])
def test_border_extrema_stay_in_unit_range(edge: str, hidden_edge: bool, size: tuple[int, int]) -> None:
    """A 0/1 step on the outermost line, where clamped taps pile onto one pixel."""
    frame = np.zeros((9, 11, 4), np.float32)
    frame[..., 3] = 1.0
    line = {
        "left": (slice(None), 0),
        "right": (slice(None), -1),
        "top": (0, slice(None)),
        "bottom": (-1, slice(None)),
        "corner": (0, 0),
    }[edge]
    frame[line + (slice(0, 3),)] = 1.0
    if hidden_edge:
        # White behind alpha 0 must not leak; the white step moves one pixel in.
        frame[line + (3,)] = 0.0
        inner = {"left": (slice(None), 1), "right": (slice(None), -2), "top": (1, slice(None))}
        inner |= {"bottom": (-2, slice(None)), "corner": (1, 1)}
        frame[inner[edge] + (slice(0, 3),)] = 1.0
    reference = _mask_reference(frame, *size)
    for quality in QUALITIES:
        actual, opts = _upscale(frame, size, {"quality": quality})
        assert np.isfinite(actual).all()
        assert float(actual.min()) >= 0.0 and float(actual.max()) <= 1.0, (quality, opts["_scale_path"])
        worst, _rms = _float_errors(actual, reference)
        assert worst <= _LEVEL, f"{quality} {opts['_scale_path']}: max {worst:.3e}"
        if not hidden_edge:
            assert float(actual[..., 0].max()) > 0.95, "the white border line was flattened"


def _checkerboard(corner: tuple[float, float, float, float]) -> np.ndarray:
    """The #1151 case: 9 rows x 11 columns, RGB (x+y)%2, top-left pixel replaced."""
    yy, xx = np.mgrid[:9, :11]
    frame = np.ones((9, 11, 4), np.float32)
    frame[..., :3] = ((yy + xx) % 2)[..., None]
    frame[0, 0] = corner
    return frame


@pytest.mark.parametrize(
    ("size", "balanced_path"),
    [((19, 15), "cpu-taps-mask-fallback"), ((22, 18), "cpu-sgemm-opencv")],
)
def test_hidden_colour_under_zero_alpha_does_not_change_output(size, balanced_path) -> None:
    green = _checkerboard((0.0, 1.0, 0.0, 0.0))
    magenta = _checkerboard((1.0, 0.0, 1.0, 0.0))
    exact = _mask_reference(green, *size)
    for quality in QUALITIES:
        a, opts = _upscale(green, size, {"quality": quality})
        b, _ = _upscale(magenta, size, {"quality": quality})
        if quality == "balanced":
            assert opts["_scale_path"] == balanced_path
        np.testing.assert_array_equal(a, b, err_msg=f"{quality} {opts['_scale_path']} saw the hidden colour")
        worst, _rms = _float_errors(a, exact)
        assert worst <= _LEVEL
    # The same corner at alpha 0.5 is visible, so the comparison above is not vacuous.
    a, _ = _upscale(_checkerboard((0.0, 1.0, 0.0, 0.5)), size, {"quality": "balanced"})
    b, _ = _upscale(_checkerboard((1.0, 0.0, 1.0, 0.5)), size, {"quality": "balanced"})
    assert not np.array_equal(a, b)


_SPRITE_COLOURS = np.array(
    [(0, 0, 0, 0), (230, 40, 40, 255), (40, 200, 60, 255), (30, 60, 220, 255), (245, 245, 245, 255)], np.uint8
)


def _sprite_gif(path) -> None:
    """Odd-sized flat-colour sprite on a transparent background, moving, three durations."""
    frames = []
    for step in range(3):
        index = np.zeros((15, 21), np.uint8)
        index[2:13, 2:19] = 4
        index[4:11, 3 + 3 * step : 9 + 3 * step] = 1
        index[6:9, 10:17] = 2
        index[11, 4:16] = 3
        frames.append(Image.fromarray(_SPRITE_COLOURS[index], "RGBA"))
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=[40, 50, 60], loop=0, disposal=2)


@pytest.mark.parametrize("stream", [False, True], ids=["in-memory", "stream"])
def test_decoded_gif_colour_error_on_visible_pixels(tmp_path, monkeypatch, stream: bool) -> None:
    if stream:
        monkeypatch.setattr(encode, "STREAM_RGBA_BYTES", 1)
    source, output = tmp_path / "sprite.gif", tmp_path / "out.gif"
    _sprite_gif(source)
    result = resample_gif(str(source), str(output), dict(_PIPELINE))
    assert result["success"] is True, result["message"]
    assert (result["path"]["device"], result["path"]["kernel"]) == ("cpu", "cpu-sgemm-opencv")
    original, decoded = decode_gif(str(source)), decode_gif(str(output))
    assert decoded.durations == original.durations == [40, 50, 60]
    for index, (src, out) in enumerate(zip(original.frames, decoded.frames, strict=True)):
        reference = _mask_reference(src.astype(np.float32) / 255.0, 42, 30)
        got = out.astype(np.float32) / 255.0
        # GIF alpha is binary at 0.5; skip pixels within float noise of the threshold.
        solid = reference[..., 3] >= 0.5 + 2 * _LEVEL
        clear = reference[..., 3] <= 0.5 - 2 * _LEVEL
        assert np.all(got[..., 3][solid] == 1.0), f"frame {index}: visible pixel became transparent"
        assert np.all(got[..., 3][clear] == 0.0), f"frame {index}: transparent pixel became visible"
        error = np.abs(got[..., :3][solid] - reference[..., :3][solid])
        mean, worst = float(error.mean()), float(error.max())
        label = "stream" if stream else "in-memory"
        print(f"decoded GIF frame {index} ({label}): mean {mean * 255:.2f}/255, max {worst * 255:.1f}/255")
        # Palette and ordered dither, not the scaler: about 5/255 mean and 37/255 max today.
        assert mean <= 8 * _LEVEL
        assert worst <= 48 * _LEVEL


def _assemble(path, width: int, height: int, frames: list[np.ndarray], palette: np.ndarray, delay_cs: int) -> None:
    """Full-frame GIF with no merging, so identical consecutive frames stay separate frames."""
    out = bytearray(b"GIF89a" + struct.pack("<HH", width, height) + bytes([0xF7, 0, 0]) + palette.tobytes())
    out += b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"
    for index in frames:
        out += b"\x21\xf9\x04\x04" + struct.pack("<H", delay_cs) + b"\x00\x00"
        out += b"\x2c" + struct.pack("<HHHH", 0, 0, width, height) + b"\x00\x08"
        out += _encode_lzw_subblocks(np.ascontiguousarray(index, np.uint8)) + b"\x00"
    out += b"\x3b"
    path.write_bytes(bytes(out))


def _raw_indices(path) -> list[np.ndarray]:
    """Each frame's palette indices as written, before compositing."""
    info, records = scan_gif(str(path))
    data = path.read_bytes()
    frames = []
    for rec in records:
        screen = struct.pack("<HH", rec.width, rec.height) + bytes([0x80 | info.gct_bits, 0, 0])
        descriptor = b"\x2c" + struct.pack("<HHHH", 0, 0, rec.width, rec.height) + bytes([rec.flags])
        mini = b"GIF89a" + screen + info.gct + descriptor + rec.lct + data[rec.start : rec.end] + b"\x3b"
        with Image.open(io.BytesIO(mini)) as image:
            assert image.mode == "P"
            frames.append(np.asarray(image).copy())
    return frames


def _timeline(frames: list[np.ndarray], durations: list[int]) -> list[np.ndarray]:
    """One entry per 10 ms, so a writer that merges identical frames compares like one that does not."""
    return [frame for frame, duration in zip(frames, durations, strict=True) for _ in range(duration // 10)]


@pytest.mark.parametrize("stream", [False, True], ids=["in-memory", "stream"])
def test_identical_frames_and_a_static_region_keep_their_output(tmp_path, monkeypatch, stream: bool) -> None:
    if stream:
        monkeypatch.setattr(encode, "STREAM_RGBA_BYTES", 1)
    palette = np.zeros((256, 3), np.uint8)
    palette[:, 0] = np.arange(256)
    palette[:, 1] = 255 - np.arange(256)
    palette[:, 2] = (np.arange(256) * 7) % 256
    palette[250] = (250, 250, 20)
    yy, xx = np.mgrid[:21, :21]
    background = (1 + (xx * 9 + yy * 3) % 200).astype(np.uint8)
    frames = []
    for left in (2, 8, 8, 14):  # frames 1 and 2 are identical
        index = background.copy()
        index[2:7, left : left + 5] = 250
        frames.append(index)
    source, output = tmp_path / "moving.gif", tmp_path / "out.gif"
    _assemble(source, 21, 21, frames, palette, delay_cs=5)
    result = resample_gif(str(source), str(output), dict(_PIPELINE))
    assert result["success"] is True, result["message"]
    clip = decode_gif(str(output))
    slots = _timeline(clip.frames, clip.durations)
    assert len(slots) == 20
    # The square spans source rows 2..6. Lanczos3 taps and the dering box reach 3 source rows, so
    # output rows from 26 on (source row 12.75 and later) never see it.
    static = slice(26, None)
    moving = [slots[5 * k] for k in range(4)]
    changed = [
        float(np.mean(np.any(a[static] != b[static], axis=-1))) for a, b in zip(moving, moving[1:], strict=False)
    ]
    print(f"temporal ({'stream' if stream else 'in-memory'}): static-region pixels changed per step {changed}")
    assert not np.array_equal(moving[0][:12], moving[1][:12]), "the square did not move"
    np.testing.assert_array_equal(moving[1], moving[2], err_msg="identical input frames decoded differently")
    assert changed == [0.0, 0.0, 0.0]
    if stream:
        # The stream writer emits every frame in full, so the indices themselves can be compared.
        indices = _raw_indices(output)
        assert len(indices) == 4
        np.testing.assert_array_equal(indices[1], indices[2])
        for later in indices[1:]:
            np.testing.assert_array_equal(indices[0][static], later[static])
