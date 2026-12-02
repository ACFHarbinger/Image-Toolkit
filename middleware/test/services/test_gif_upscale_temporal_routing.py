"""Whole-clip versus per-frame routing follows AlgorithmSpec.temporal, not the device (#1124)."""

from __future__ import annotations

import numpy as np
import pytest
from middleware.src.services.media.gif_upscale import encode, registry
from middleware.src.services.media.gif_upscale.base import AlgorithmSpec, RegisteredAlgorithm
from middleware.src.services.media.gif_upscale.pipeline import resample_gif
from PIL import Image


def _clip(path, frames: int = 3) -> None:
    colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)]
    images = [Image.new("RGB", (6, 4), colors[index % len(colors)]) for index in range(frames)]
    images[0].save(path, format="GIF", save_all=True, append_images=images[1:], duration=40, loop=0)
    for image in images:
        image.close()


def _register(monkeypatch, algorithm_id: str, *, temporal: bool) -> list[int]:
    """A CPU neural backend that records how many frames each call gets."""
    calls: list[int] = []

    def upscale(frames, scale, opts):
        del opts
        calls.append(len(frames))
        factor = int(scale)
        return [np.repeat(np.repeat(frame, factor, axis=0), factor, axis=1) for frame in frames]

    spec = AlgorithmSpec(
        id=algorithm_id,
        family="test",
        content="any",
        kind="neural",
        supports_scale=frozenset({2.0}),
        supports_downscale=False,
        needs_gpu=False,
        vram_mb_estimate=0,
        license="MIT",
        weights_sha256=None,
        available=lambda: (True, ""),
        temporal=temporal,
    )
    registry.load_backends()
    monkeypatch.setitem(registry._ALGORITHMS, algorithm_id, RegisteredAlgorithm(spec, upscale))
    return calls


def _params(algorithm_id: str, events: list[str]) -> dict:
    return {
        "algorithm": algorithm_id,
        "mode": "factor",
        "factor": 2,
        "progress": lambda stage, done, total: events.append(stage),
    }


def test_specs_default_to_per_frame() -> None:
    spec = registry.get_algorithm("nearest").spec
    assert spec.temporal is False


def test_temporal_backend_gets_the_whole_clip_with_a_progress_callback(tmp_path, monkeypatch) -> None:
    calls = _register(monkeypatch, "test-temporal-cpu", temporal=True)
    source = tmp_path / "clip.gif"
    _clip(source)
    events: list[str] = []
    result = resample_gif(str(source), str(tmp_path / "out.gif"), _params("test-temporal-cpu", events))
    assert result["success"] is True, result["message"]
    assert calls == [3]
    assert "scale" in events


def test_cpu_neural_backend_is_not_treated_as_temporal(tmp_path, monkeypatch) -> None:
    calls = _register(monkeypatch, "test-frame-neural-cpu", temporal=False)
    source = tmp_path / "clip.gif"
    _clip(source)
    events: list[str] = []
    result = resample_gif(str(source), str(tmp_path / "out.gif"), _params("test-frame-neural-cpu", events))
    assert result["success"] is True, result["message"]
    assert calls == [1, 1, 1]


def test_stream_path_refuses_a_temporal_backend(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(encode, "STREAM_RGBA_BYTES", 1)
    calls = _register(monkeypatch, "test-temporal-stream", temporal=True)
    source = tmp_path / "clip.gif"
    output = tmp_path / "out.gif"
    _clip(source)
    result = resample_gif(str(source), str(output), _params("test-temporal-stream", []))
    assert result["success"] is False
    assert "whole clip" in result["message"]
    assert calls == []
    assert not output.exists()


def test_stream_path_still_runs_a_per_frame_cpu_neural_backend(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(encode, "STREAM_RGBA_BYTES", 1)
    calls = _register(monkeypatch, "test-frame-neural-stream", temporal=False)
    source = tmp_path / "clip.gif"
    output = tmp_path / "out.gif"
    _clip(source)
    result = resample_gif(str(source), str(output), _params("test-frame-neural-stream", []))
    assert result["success"] is True, result["message"]
    assert calls and set(calls) == {1}
    with Image.open(output) as written:
        assert written.size == (12, 8)
        assert getattr(written, "n_frames", 1) == 3


@pytest.mark.parametrize("algorithm_id", ["dove", "seedvr2", "flashvsr"])
def test_video_backends_still_get_the_whole_clip(algorithm_id: str) -> None:
    # They do not set temporal yet; needs_gpu keeps them on the whole-clip call.
    spec = registry.get_algorithm(algorithm_id).spec
    assert spec.temporal or spec.needs_gpu
