"""Streaming palette samples follow the scheduler's OOM rule (#1172): one OOM is retried, not fatal."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from middleware.src.services.media.gif_upscale import pipeline
from middleware.src.services.media.gif_upscale.gpu_schedule import _is_cuda_oom
from PIL import Image


class OutOfMemoryError(RuntimeError):
    """Named like torch.cuda.OutOfMemoryError."""


class _FakeSession:
    device_name = "cuda:0"
    device_index = 0
    batch_size = 1

    def __init__(self, failures: list[BaseException | None]) -> None:
        self._failures = list(failures)
        self._closed = False
        self.calls = 0
        self.released = 0

    def scale_batch_uint8(self, frames):
        self.calls += 1
        failure = self._failures.pop(0) if self._failures else None
        if failure is not None:
            raise failure
        return [np.zeros((frame.shape[0] * 2, frame.shape[1] * 2, 4), dtype=np.uint8) for frame in frames]

    def release_cached_memory(self) -> None:
        self.released += 1

    def close(self) -> None:
        self._closed = True


def _clip(path: Path, frames: int = 3) -> None:
    images = [Image.new("RGB", (8, 6), (index * 40, 10, 200)) for index in range(frames)]
    images[0].save(path, format="GIF", save_all=True, append_images=images[1:], duration=40, loop=0)
    for image in images:
        image.close()


def _samples(path: Path, session: _FakeSession) -> tuple[list[np.ndarray], dict]:
    params = {"algorithm": "lanczos", "mode": "factor", "factor": 2}
    registered, scale, width, height, algorithm_id = pipeline._prepare_scale(params, "gif", 8, 6)
    opts: dict = {"size": (width, height), "params": params}
    samples, _count, _loop = pipeline._palette_samples(
        str(path), registered, scale, opts, algorithm_id, pipeline._stage_timings(), gpu_session=session
    )
    return samples, opts


def test_fake_oom_is_recognised() -> None:
    assert _is_cuda_oom(OutOfMemoryError("CUDA out of memory"))


def test_one_oom_frees_the_cache_and_keeps_the_card(tmp_path: Path) -> None:
    source = tmp_path / "clip.gif"
    _clip(source)
    session = _FakeSession([OutOfMemoryError("CUDA out of memory"), None, OutOfMemoryError("again"), None])
    samples, opts = _samples(source, session)
    assert len(samples) == 3
    assert session._closed is False
    assert session.released == 2
    assert session.calls == 5
    assert opts.get("_device") != "cpu"
    # One note, even though two samples hit an OOM.
    assert opts["_gpu_fallback"] == "cuda:0 out of memory on a palette sample and retried on cuda:0"


def test_second_oom_on_one_sample_retires_the_card_to_cpu(tmp_path: Path) -> None:
    source = tmp_path / "clip.gif"
    _clip(source)
    session = _FakeSession([OutOfMemoryError("first"), OutOfMemoryError("second")])
    samples, opts = _samples(source, session)
    assert len(samples) == 3
    assert session._closed is True
    assert session.calls == 2
    assert opts["_device"] == "cpu"
    assert "retried on cuda:0" in opts["_gpu_fallback"]
    assert "GPU sample scale failed (second); fell back to CPU" in opts["_gpu_fallback"]


def test_other_errors_still_fall_back_at_once(tmp_path: Path) -> None:
    source = tmp_path / "clip.gif"
    _clip(source)
    session = _FakeSession([RuntimeError("driver gone")])
    _samples_list, opts = _samples(source, session)
    assert session._closed is True
    assert session.released == 0
    assert opts["_gpu_fallback"] == "GPU sample scale failed (driver gone); fell back to CPU"


def test_stream_schedule_still_gets_the_card_after_a_sample_oom(tmp_path, monkeypatch) -> None:
    from middleware.src.services.media.gif_upscale import gpu_schedule

    source = tmp_path / "clip.gif"
    _clip(source)
    session = _FakeSession([OutOfMemoryError("CUDA out of memory")])
    handed: list[list] = []

    def schedule(live, *_args, **_kwargs):
        handed.append(list(live))
        return {"frames": None}

    monkeypatch.setattr(gpu_schedule, "schedule_gif_frames", schedule)
    params = {"algorithm": "lanczos", "mode": "factor", "factor": 2}
    registered, scale, width, height, algorithm_id = pipeline._prepare_scale(params, "gif", 8, 6)
    opts: dict = {"size": (width, height), "params": params}
    result = pipeline._resample_gif_stream_scheduled(
        str(source),
        str(tmp_path / "out.gif"),
        params,
        opts,
        pipeline._stage_timings(),
        None,
        registered,
        scale,
        width,
        height,
        algorithm_id,
        [session],
    )
    assert result["success"] is True
    assert handed == [[session]]
    assert "retried on cuda:0" in result["message"]
