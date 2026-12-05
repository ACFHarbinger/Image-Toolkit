"""Flow-guided flicker reduction (G3-D, #1142)."""

from __future__ import annotations

import numpy as np
import pytest
from middleware.src.services.media.gif_upscale import pipeline
from middleware.src.services.media.gif_upscale.base import AlgorithmError
from middleware.src.services.media.gif_upscale.job_settings import with_job_settings
from middleware.src.services.media.gif_upscale.temporal import FlickerFilter, reduce_flicker, temporal_mode
from PIL import Image

cv2 = pytest.importorskip("cv2")

_PAN = 2  # source pixels per frame
_SCALE = 2


def _texture(height: int, width: int, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    base = cv2.GaussianBlur(rng.random((height, width)).astype(np.float32), (0, 0), 2.0)
    return (base - base.min()) / (base.max() - base.min())


def _panning_clip(frames: int = 8, size: int = 48, noise: float = 0.05, seed: int = 1):
    """Source frames pan left by _PAN; outputs are a 2x cubic upscale plus independent per-frame noise."""
    rng = np.random.default_rng(seed)
    base = _texture(size, size + _PAN * frames)
    src, out = [], []
    for index in range(frames):
        gray = base[:, index * _PAN : index * _PAN + size]
        frame = np.dstack([gray, gray * 0.8, 1.0 - gray, np.ones_like(gray)]).astype(np.float32)
        src.append(frame)
        up = cv2.resize(frame, (size * _SCALE, size * _SCALE), interpolation=cv2.INTER_CUBIC)
        up[:, :, :3] += rng.normal(0.0, noise, up[:, :, :3].shape).astype(np.float32)
        out.append(np.clip(up, 0.0, 1.0))
    return src, out


def _warped_error(frames: list[np.ndarray]) -> float:
    """Mean |out[k] - out[k-1] shifted by the known pan|, away from the borders."""
    shift = _PAN * _SCALE
    margin = 8
    errors = []
    for index in range(1, len(frames)):
        current = frames[index][margin:-margin, margin : -margin - shift, :3]
        previous = frames[index - 1][margin:-margin, margin + shift : -margin, :3]
        errors.append(float(np.abs(current - previous).mean()))
    return float(np.mean(errors))


@pytest.mark.parametrize("mode", ["flow", "flow_anime"])
def test_panning_noise_has_lower_warped_error_after_the_pass(mode: str) -> None:
    src, out = _panning_clip()
    smoothed = reduce_flicker(src, out, mode)
    before = _warped_error(out)
    after = _warped_error(smoothed)
    assert after < before * (0.6 if mode == "flow" else 0.8), (before, after)


def test_anime_mode_copies_held_frames_exactly() -> None:
    src, out = _panning_clip(frames=4)
    held_src = [src[0], src[0].copy(), src[1], src[1].copy()]
    rng = np.random.default_rng(7)
    noisy = []
    for frame in (out[0], out[0], out[1], out[1]):
        frame = frame.copy()
        frame[:, :, :3] = np.clip(frame[:, :, :3] + rng.normal(0, 0.05, frame[:, :, :3].shape), 0, 1)
        noisy.append(frame.astype(np.float32))
    smoothed = reduce_flicker(held_src, noisy, "flow_anime")
    assert np.array_equal(smoothed[1], smoothed[0])
    assert np.array_equal(smoothed[3], smoothed[2])
    assert not np.array_equal(smoothed[2], smoothed[1])
    # Plain flow mode blends instead of copying.
    assert not np.array_equal(reduce_flicker(held_src, noisy, "flow")[1], smoothed[0])


def test_alpha_is_never_touched() -> None:
    src, out = _panning_clip(frames=5)
    for index, frame in enumerate(out):
        frame[:, :, 3] = np.linspace(0.0, 1.0, frame.shape[1], dtype=np.float32)[None, :] * (index + 1) / 5
    smoothed = reduce_flicker(src, out, "flow")
    for before, after in zip(out, smoothed, strict=True):
        assert np.array_equal(before[:, :, 3], after[:, :, 3])


def test_one_frame_clip_and_off_are_no_ops() -> None:
    src, out = _panning_clip(frames=1)
    assert reduce_flicker(src, out, "flow")[0] is out[0]
    src, out = _panning_clip(frames=3)
    assert all(a is b for a, b in zip(reduce_flicker(src, out, "off"), out, strict=True))


def test_uint8_frames_come_back_as_uint8() -> None:
    src, out = _panning_clip(frames=3)
    src8 = [np.rint(frame * 255).astype(np.uint8) for frame in src]
    out8 = [np.rint(frame * 255).astype(np.uint8) for frame in out]
    flicker = FlickerFilter("flow")
    results = [flicker.step(s, o) for s, o in zip(src8, out8, strict=True)]
    assert all(frame.dtype == np.uint8 and frame.shape == out8[0].shape for frame in results)
    assert np.array_equal(results[0], out8[0])


def test_unknown_mode_raises() -> None:
    with pytest.raises(AlgorithmError, match="temporal mode"):
        temporal_mode({"temporal": "raft"})
    assert temporal_mode({}) == "off"


class _Store:
    def __init__(self, values: dict | None = None) -> None:
        self.values = values or {}

    def get(self, key, default=None):
        return self.values.get(key, default)


def test_job_setting_fills_temporal_and_a_request_wins() -> None:
    assert with_job_settings({}, _Store())["temporal"] == "off"
    assert with_job_settings({}, _Store({"gif_upscale.temporal": "flow_anime"}))["temporal"] == "flow_anime"
    assert with_job_settings({}, _Store({"gif_upscale.temporal": "bogus"}))["temporal"] == "off"
    assert with_job_settings({"temporal": "flow"}, _Store({"gif_upscale.temporal": "off"}))["temporal"] == "flow"


def _write_panning_gif(path, frames: int = 6, size: int = 24) -> None:
    base = _texture(size, size + _PAN * frames, seed=3)
    images = []
    for index in range(frames):
        gray = base[:, index * _PAN : index * _PAN + size]
        rgb = np.dstack([gray, gray * 0.8, 1.0 - gray])
        images.append(Image.fromarray(np.rint(rgb * 255).astype(np.uint8), "RGB"))
    images[0].save(path, save_all=True, append_images=images[1:], duration=50, loop=0)


def _gif_frames(path) -> list[np.ndarray]:
    with Image.open(path) as gif:
        out = []
        for index in range(gif.n_frames):
            gif.seek(index)
            out.append(np.asarray(gif.convert("RGBA")).copy())
    return out


def _params(**extra) -> dict:
    base = {"algorithm": "bicubic", "mode": "factor", "factor": 2, "workers": 1, "temporal": "off"}
    base.update(extra)
    return base


def test_in_memory_gif_runs_the_pass_and_records_it(tmp_path) -> None:
    source = tmp_path / "pan.gif"
    _write_panning_gif(source)
    plain = pipeline.resample_gif(str(source), str(tmp_path / "off.gif"), _params())
    smoothed = pipeline.resample_gif(str(source), str(tmp_path / "flow.gif"), _params(temporal="flow"))
    assert plain["success"] and smoothed["success"], (plain, smoothed)
    assert "temporal" not in plain["path"]
    assert smoothed["path"]["temporal"] == "flow"
    assert "temporal=flow" in smoothed["message"]
    off, flow = _gif_frames(tmp_path / "off.gif"), _gif_frames(tmp_path / "flow.gif")
    assert len(off) == len(flow) == 6
    assert any(not np.array_equal(a, b) for a, b in zip(off[1:], flow[1:], strict=True))


def test_bad_temporal_mode_fails_the_job(tmp_path) -> None:
    source = tmp_path / "pan.gif"
    _write_panning_gif(source, frames=2)
    result = pipeline.resample_gif(str(source), str(tmp_path / "out.gif"), _params(temporal="raft"))
    assert result["success"] is False
    assert "temporal mode" in result["message"]


@pytest.mark.parametrize("workers", [1, 3])
def test_stream_path_smooths_frames_in_display_order(tmp_path, monkeypatch, workers: int) -> None:
    source = tmp_path / "pan.gif"
    _write_panning_gif(source, frames=7)
    monkeypatch.setattr(pipeline, "_needs_stream", lambda *_args: True)
    seen: list[np.ndarray] = []

    class Spy(FlickerFilter):
        def step(self, src, output):
            seen.append(np.asarray(src).copy())
            return super().step(src, output)

    monkeypatch.setattr(pipeline, "FlickerFilter", Spy)
    result = pipeline.resample_gif(str(source), str(tmp_path / "s.gif"), _params(temporal="flow", workers=workers))
    assert result["success"], result
    assert result["path"]["temporal"] == "flow"
    expected = _gif_frames(source)
    assert len(seen) == len(expected) == 7
    assert all(np.array_equal(a, b) for a, b in zip(seen, expected, strict=True))
    plain = pipeline.resample_gif(str(source), str(tmp_path / "p.gif"), _params(workers=workers))
    assert plain["success"] and "temporal" not in plain["path"]
    assert len(seen) == 7  # the off path never builds a filter
    out, off = _gif_frames(tmp_path / "s.gif"), _gif_frames(tmp_path / "p.gif")
    assert any(not np.array_equal(a, b) for a, b in zip(out[1:], off[1:], strict=True))


class _DoublingSession:
    """A fake leased card: 2x nearest scale, every pixel indexed to 0."""

    device_index = 0
    device_name = "cuda:0"
    batch_size = 4

    def __init__(self) -> None:
        self.closed = 0

    def scale_batch_uint8(self, frames):
        return [np.asarray(frame, dtype=np.uint8).repeat(_SCALE, 0).repeat(_SCALE, 1) for frame in frames]

    def index_batch_uint8(self, frames):
        return np.zeros((len(frames), *np.asarray(frames[0]).shape[:2]), dtype=np.uint8)

    def prepare_palette(self, palette, transparent: bool, dither: str, quality: str) -> None:
        del palette, transparent, dither, quality

    def release_cached_memory(self) -> None:
        pass

    def close(self) -> None:
        self.closed += 1


def _lease(monkeypatch) -> _DoublingSession:
    from middleware.src.services.media.gif_upscale import gpu_schedule

    session = _DoublingSession()
    monkeypatch.setattr(gpu_schedule, "acquire_gpu_sessions", lambda **_kwargs: ([session], None))
    return session


def test_in_memory_gpu_path_smooths_between_scale_and_index(tmp_path, monkeypatch) -> None:
    from middleware.src.services.media.gif_upscale import gpu_schedule

    session = _lease(monkeypatch)
    calls: list[str] = []
    schedule = gpu_schedule.schedule_gif_frames

    def spy_schedule(*args, **kwargs):
        calls.append(kwargs["op"])
        return schedule(*args, **kwargs)

    def spy_flicker(src, out, mode):
        calls.append(f"flicker:{mode}")
        return reduce_flicker(src, out, mode)

    monkeypatch.setattr(gpu_schedule, "schedule_gif_frames", spy_schedule)
    monkeypatch.setattr(pipeline, "reduce_flicker", spy_flicker)
    source = tmp_path / "pan.gif"
    _write_panning_gif(source)
    params = _params(algorithm="lanczos3-dering", encoder="temporal", temporal="flow")
    result = pipeline.resample_gif(str(source), str(tmp_path / "gpu.gif"), params)
    assert result["success"], result
    assert result["path"]["temporal"] == "flow"
    assert calls == ["scale", "flicker:flow", "index"]
    assert session.closed == 1


def test_stream_gpu_lease_is_released_for_the_cpu_temporal_pass(tmp_path, monkeypatch) -> None:
    session = _lease(monkeypatch)
    monkeypatch.setattr(pipeline, "_needs_stream", lambda *_args: True)
    source = tmp_path / "pan.gif"
    _write_panning_gif(source)
    params = _params(algorithm="lanczos3-dering", temporal="flow")
    result = pipeline.resample_gif(str(source), str(tmp_path / "s.gif"), params)
    assert result["success"], result
    assert result["path"]["temporal"] == "flow"
    assert result["path"]["device"] == "cpu"
    assert "temporal pass streams on CPU; GPU lease released" in result["message"]
    assert session.closed == 1
