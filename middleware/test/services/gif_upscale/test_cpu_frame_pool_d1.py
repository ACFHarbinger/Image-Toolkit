"""CPU frame thread pool and native thread caps for one GIF job (#1163, #1157)."""

from __future__ import annotations

import multiprocessing
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from middleware.src.services.media.gif_upscale import encode, parallel_decode, pipeline, threads
from middleware.src.services.media.gif_upscale.base import ResampleCancelled
from middleware.src.services.media.gif_upscale.encode_pool import FrameEncodePool
from PIL import Image

cv2 = pytest.importorskip("cv2")
threadpoolctl = pytest.importorskip("threadpoolctl")


def _clip(path: Path, frames: int = 6, size: tuple[int, int] = (160, 120)) -> None:
    width, height = size
    ys, xs = np.mgrid[0:height, 0:width]
    images = []
    for index in range(frames):
        rgb = np.stack(
            [(xs * 255 // width + index * 20) % 256, (ys * 255 // height) % 256, ((xs + ys + index * 9) * 3) % 256],
            axis=-1,
        ).astype(np.uint8)
        images.append(Image.fromarray(rgb, "RGB"))
    images[0].save(
        path, format="GIF", save_all=True, append_images=images[1:], duration=[40, 60] * (frames // 2), loop=0
    )
    for image in images:
        image.close()


def _frame_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name.startswith("gif-frame")]


def _spy_threads(monkeypatch: pytest.MonkeyPatch, module, name: str) -> set[str]:
    seen: set[str] = set()
    original = getattr(module, name)

    def spy(*args, **kwargs):
        seen.add(threading.current_thread().name)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, spy)
    return seen


def _params(workers: int, **extra) -> dict:
    return {"algorithm": "lanczos", "mode": "factor", "factor": 2, "workers": workers, **extra}


@pytest.mark.parametrize("workers", [2, 4])
def test_stream_path_threads_scale_and_index_with_identical_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workers: int
) -> None:
    monkeypatch.setattr(pipeline, "_needs_stream", lambda *_args: True)
    source = tmp_path / "clip.gif"
    _clip(source)
    serial = tmp_path / "serial.gif"
    assert pipeline.resample_gif(str(source), str(serial), _params(1))["success"] is True
    scaled_on = _spy_threads(monkeypatch, pipeline, "_one_frame")
    pooled = tmp_path / "pooled.gif"
    result = pipeline.resample_gif(str(source), str(pooled), _params(workers))
    assert result["success"] is True
    assert any(name.startswith("gif-frame") for name in scaled_on)
    assert pooled.read_bytes() == serial.read_bytes()
    assert not _frame_threads()
    assert not multiprocessing.active_children()


@pytest.mark.parametrize("workers", [2, 4])
@pytest.mark.parametrize("with_progress", [False, True])
def test_in_memory_path_threads_scale_and_index_with_identical_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workers: int, with_progress: bool
) -> None:
    source = tmp_path / "clip.gif"
    _clip(source)
    extra = {"progress": lambda *_args: None} if with_progress else {}
    serial = tmp_path / "serial.gif"
    assert pipeline.resample_gif(str(source), str(serial), _params(1, **extra))["success"] is True
    scaled_on = _spy_threads(monkeypatch, pipeline, "_one_frame")
    indexed_on = _spy_threads(monkeypatch, encode, "_indexes")
    pooled = tmp_path / "pooled.gif"
    assert pipeline.resample_gif(str(source), str(pooled), _params(workers, **extra))["success"] is True
    assert any(name.startswith("gif-frame") for name in scaled_on)
    assert any(name.startswith("gif-frame") for name in indexed_on)
    assert pooled.read_bytes() == serial.read_bytes()
    assert not _frame_threads()


@pytest.mark.parametrize("stream", [True, False])
def test_cancel_mid_job_leaves_no_threads_children_or_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stream: bool
) -> None:
    if stream:
        monkeypatch.setattr(pipeline, "_needs_stream", lambda *_args: True)
    source = tmp_path / "clip.gif"
    _clip(source, frames=8)
    output = tmp_path / "out.gif"
    stage = "scale_encode" if stream else "scale"

    def progress(name: str, done: int, _total: int) -> None:
        if name == stage and done >= 3:
            raise ResampleCancelled

    with pytest.raises(ResampleCancelled):
        pipeline.resample_gif(str(source), str(output), _params(2, progress=progress))
    assert not output.exists()
    assert not _frame_threads()
    assert not multiprocessing.active_children()


def test_ordered_map_keeps_order_and_bounds_running_calls() -> None:
    lock = threading.Lock()
    running = 0
    peak = 0

    def job(value: int) -> int:
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(0.002 * (10 - value))  # later items finish first
        with lock:
            running -= 1
        return value * 10

    assert list(threads.ordered_map(job, range(10), 3)) == [value * 10 for value in range(10)]
    assert 1 < peak <= 3
    assert not _frame_threads()


def test_ordered_map_first_call_is_inline_and_close_joins_threads() -> None:
    names: list[str] = []
    pulled: list[int] = []

    def items():
        for value in range(50):
            pulled.append(value)
            yield value

    def job(value: int) -> int:
        names.append(threading.current_thread().name)
        return value

    results = threads.ordered_map(job, items(), 2)
    assert next(results) == 0
    assert names[0] == threading.current_thread().name
    assert next(results) == 1
    results.close()
    assert len(pulled) < 50
    assert not _frame_threads()


def test_job_thread_limits_cap_and_restore_parent() -> None:
    def blas() -> list[int]:
        return sorted({int(info["num_threads"]) for info in threadpoolctl.threadpool_info()})

    before_cv2, before_blas = cv2.getNumThreads(), blas()
    with threads.job_thread_limits(1):
        assert cv2.getNumThreads() == before_cv2
        assert blas() == before_blas
    budget4, budget8 = threads.frame_thread_budget(4), threads.frame_thread_budget(8)
    with threads.job_thread_limits(4):
        assert cv2.getNumThreads() == budget4
        assert max(blas()) <= budget4
        with threads.job_thread_limits(8):
            assert cv2.getNumThreads() == budget8
            assert max(blas()) <= budget8
        assert cv2.getNumThreads() == budget4
    assert cv2.getNumThreads() == before_cv2
    assert blas() == before_blas


def _assert_one_thread(report: dict) -> None:
    assert report["blas"]
    assert set(report["blas"]) == {1}
    assert report["cv2"] == 1


def test_decode_pool_children_run_one_native_thread() -> None:
    pool = parallel_decode._decode_pool(1)
    try:
        _assert_one_thread(pool.submit(threads.native_thread_report).result(timeout=120))
    finally:
        pool.shutdown(wait=True)


def test_encode_pool_children_run_one_native_thread() -> None:
    pool = FrameEncodePool(2)
    try:
        _assert_one_thread(pool._mp.apply_async(threads.native_thread_report).get(timeout=120))
    finally:
        pool.abort()


def _cpu_cases() -> list[tuple[str, float]]:
    from middleware.src.services.media.gif_upscale.registry import get_algorithm, list_algorithms

    cases = []
    for row in list_algorithms():
        registered = get_algorithm(row["id"])
        spec = registered.spec
        if spec.needs_gpu or "gif" not in spec.containers or not spec.available()[0]:
            continue
        factors = [float(min(spec.supports_scale)) if spec.supports_scale else 2.0]
        if ".downscale." in registered.upscale.__module__:
            factors = []  # these refuse to upscale
        if spec.supports_downscale:
            factors.append(0.5)
        cases.extend((spec.id, factor) for factor in factors)
    return cases


@pytest.mark.parametrize(("algorithm", "factor"), _cpu_cases())
def test_every_cpu_algorithm_gives_the_same_bytes_on_frame_threads(
    tmp_path: Path, algorithm: str, factor: float
) -> None:
    source = tmp_path / "clip.gif"
    _clip(source, frames=4, size=(48, 36))
    outputs = []
    for workers in (1, 2):
        output = tmp_path / f"workers-{workers}.gif"
        params = {"algorithm": algorithm, "mode": "factor", "factor": factor, "workers": workers}
        result = pipeline.resample_gif(str(source), str(output), params)
        assert result["success"] is True, result["message"]
        outputs.append(output.read_bytes())
    assert outputs[0] == outputs[1]
