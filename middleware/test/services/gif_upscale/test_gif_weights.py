"""Pinned weights table, ensure_weight routing, prefetch_all, and the Real-ESRGAN load path.

Every fetch is a fake. The one test that reads real weights skips when they are not cached.
"""

from __future__ import annotations

import dataclasses
import hashlib
import re
import threading
from pathlib import Path

import numpy as np
import pytest
import torch
from middleware.src.models.wrappers.esrgan_wrapper import RRDBNet
from middleware.src.services.media.gif_upscale import policy, weights
from middleware.src.services.media.gif_upscale.base import ResampleCancelled
from middleware.src.services.media.gif_upscale.neural import realesrgan_photo
from middleware.src.services.media.gif_upscale.neural.realesrgan_photo import RRDBNetX2, SRVGGNetCompact
from middleware.src.services.media.gif_upscale.policy import WeightUnavailable, ensure_weight
from middleware.src.services.media.gif_upscale.registry import get_algorithm, list_algorithms
from middleware.src.services.media.gif_upscale.weights import WEIGHTS
from PIL import Image

_VIDEO = "realesr-animevideov3.pth"


def _isolate(monkeypatch, tmp_path: Path, policy: str) -> Path:
    cache = tmp_path / "cache"
    monkeypatch.setenv("IMAGE_TOOLKIT_GIF_UPSCALE_WEIGHTS_POLICY", policy)
    monkeypatch.setenv("IMAGE_TOOLKIT_GIF_UPSCALE_CACHE", str(cache))
    monkeypatch.setattr(weights, "hub_root", lambda: tmp_path / "hub")
    return cache


def _pin(monkeypatch, filename: str, payload: bytes) -> None:
    entry = dataclasses.replace(WEIGHTS[filename], sha256=hashlib.sha256(payload).hexdigest(), size=len(payload))
    monkeypatch.setitem(WEIGHTS, filename, entry)


def _name(url: str) -> str:
    """The cache name for a pinned URL; waifu2x cache names differ from the upstream basename."""
    return next(entry.filename for entry in WEIGHTS.values() if entry.url == url)


def _no_lease(monkeypatch) -> None:
    monkeypatch.setattr("middleware.src.comfy_matrix.try_admit", lambda *_a, **_k: None)
    monkeypatch.setattr("middleware.src.comfy_matrix.gpu_lease.release", lambda *_a, **_k: None)


def test_table_pins_every_realesrgan_row() -> None:
    releases = (
        "https://github.com/xinntao/Real-ESRGAN/releases/download/",
        "https://github.com/Kiteretsu77/APISR/releases/download/",
    )
    for entry in WEIGHTS.values():
        name = entry.filename.lower()
        if not (name.startswith("realesr") or "apisr" in name):  # other backends pin their own rows
            continue
        assert entry.url.startswith(releases)
        assert entry.url.endswith("/" + entry.filename)
        assert re.fullmatch(r"[0-9a-f]{64}", entry.sha256)
        assert entry.size > 1_000_000
    for algorithm_id, filename in (
        ("realesrgan-x4plus", "RealESRGAN_x4plus.pth"),
        ("realesrgan-x2plus", "RealESRGAN_x2plus.pth"),
        ("realesrgan-general-x4v3", "realesr-general-x4v3.pth"),
        ("realesrgan-animevideov3", _VIDEO),
        ("realesrgan-anime-6b", "RealESRGAN_x4plus_anime_6B.pth"),
        ("animesr-4x", "AnimeSR_v2.pth"),
        ("apisr-rrdb-2x", "2x_APISR_RRDB_GAN_generator.pth"),
        ("apisr-rrdb-4x", "4x_APISR_RRDB_GAN_generator.pth"),
        ("apisr-grl-4x", "4x_APISR_GRL_GAN_generator.pth"),
    ):
        assert get_algorithm(algorithm_id).spec.weights_sha256 == WEIGHTS[filename].sha256


def test_resolve_downloads_once_and_verifies(tmp_path, monkeypatch) -> None:
    cache = _isolate(monkeypatch, tmp_path, "on_demand")
    _pin(monkeypatch, _VIDEO, b"video-weights")
    calls: list[str] = []

    def fetch(url: str, destination: Path) -> None:
        calls.append(url)
        destination.write_bytes(b"video-weights")

    path = weights.resolve(_VIDEO, fetch=fetch)
    assert path == cache / _VIDEO
    assert path.read_bytes() == b"video-weights"
    assert weights.resolve(_VIDEO, fetch=fetch) == path
    assert calls == [WEIGHTS[_VIDEO].url]


def test_sha_mismatch_refuses_and_leaves_nothing_behind(tmp_path, monkeypatch) -> None:
    cache = _isolate(monkeypatch, tmp_path, "on_demand")
    _pin(monkeypatch, _VIDEO, b"video-weights")

    def tampered(_url: str, destination: Path) -> None:
        destination.write_bytes(b"something else")

    with pytest.raises(WeightUnavailable, match="does not match"):
        weights.resolve(_VIDEO, fetch=tampered)
    assert list(cache.iterdir()) == []


def test_offline_never_fetches(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "offline")

    def boom(*_args) -> None:
        raise AssertionError("offline fetched")

    with pytest.raises(WeightUnavailable, match="offline"):
        weights.resolve(_VIDEO, fetch=boom)


def test_hub_copy_is_used_only_when_it_matches_and_never_deleted(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "offline")
    _pin(monkeypatch, _VIDEO, b"video-weights")
    hub_file = tmp_path / "hub" / "models--x--y" / "snapshots" / "abc" / _VIDEO
    hub_file.parent.mkdir(parents=True)
    hub_file.write_bytes(b"video-weights")
    assert weights.resolve(_VIDEO) == hub_file

    hub_file.write_bytes(b"stale bytes!!")
    weights._HASHES.clear()
    with pytest.raises(WeightUnavailable):
        weights.resolve(_VIDEO)
    assert hub_file.read_bytes() == b"stale bytes!!"


def test_concurrent_requests_fetch_once(tmp_path, monkeypatch) -> None:
    cache = tmp_path / "cache"
    payload = b"shared"
    digest = hashlib.sha256(payload).hexdigest()
    gate = threading.Event()
    calls: list[str] = []

    def slow_fetch(url: str, destination: Path) -> None:
        calls.append(url)
        gate.wait(2)
        destination.write_bytes(payload)

    results: list[Path] = []
    threads = [
        threading.Thread(
            target=lambda: results.append(
                ensure_weight("m.pth", digest, "https://example.invalid/m", "on_demand", cache=cache, fetch=slow_fetch)
            )
        )
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    gate.set()
    for thread in threads:
        thread.join(5)
    assert results == [cache / "m.pth", cache / "m.pth"]
    assert calls == ["https://example.invalid/m"]
    assert sorted(p.name for p in cache.iterdir()) == ["m.pth"]


def test_prefetch_weights_runs_only_under_prefetch_all(tmp_path, monkeypatch) -> None:
    cache = _isolate(monkeypatch, tmp_path, "on_demand")
    for filename in WEIGHTS:
        _pin(monkeypatch, filename, filename.encode())
    fetched: list[str] = []

    def fetch(url: str, destination: Path) -> None:
        fetched.append(url)
        destination.write_bytes(_name(url).encode())

    assert weights.prefetch_weights(fetch) == {}
    assert fetched == []
    assert weights.prefetch_weights(fetch, "prefetch_all") == {}
    assert sorted(p.name for p in cache.iterdir()) == sorted(WEIGHTS)


def test_prefetch_reports_failures_without_stopping(tmp_path, monkeypatch) -> None:
    cache = _isolate(monkeypatch, tmp_path, "prefetch_all")
    for filename in WEIGHTS:
        _pin(monkeypatch, filename, filename.encode())

    def fetch(url: str, destination: Path) -> None:
        name = _name(url)
        destination.write_bytes(b"bad" if name == _VIDEO else name.encode())

    failures = weights.prefetch_weights(fetch)
    assert list(failures) == [_VIDEO]
    assert sorted(p.name for p in cache.iterdir()) == sorted(set(WEIGHTS) - {_VIDEO})


def test_list_algorithms_starts_prefetch_once_under_prefetch_all(tmp_path, monkeypatch) -> None:
    cache = _isolate(monkeypatch, tmp_path, "prefetch_all")
    for filename in WEIGHTS:
        _pin(monkeypatch, filename, filename.encode())
    monkeypatch.setattr(weights, "_prefetch_thread", None)
    fetched: list[str] = []

    def fake_download(url: str, destination: Path, _progress=None) -> None:
        fetched.append(url)
        destination.write_bytes(_name(url).encode())

    monkeypatch.setattr("middleware.src.services.media.gif_upscale.policy._download", fake_download)
    list_algorithms()
    thread = weights._prefetch_thread
    assert thread is not None and thread.daemon
    thread.join(10)
    list_algorithms()
    assert weights._prefetch_thread is thread
    assert sorted(p.name for p in cache.iterdir()) == sorted(WEIGHTS)
    assert len(fetched) == len(WEIGHTS)


def test_on_demand_list_does_not_start_prefetch(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "on_demand")
    monkeypatch.setattr(weights, "_prefetch_thread", None)
    list_algorithms()
    assert weights._prefetch_thread is None


def test_forward_tiled_matches_a_whole_frame_forward(monkeypatch) -> None:
    torch.manual_seed(0)
    model = SRVGGNetCompact(num_feat=8, num_conv=2, upscale=4).eval()
    tensor = torch.rand(1, 3, 21, 17)
    with torch.no_grad():
        whole = model(tensor)
        monkeypatch.setattr(realesrgan_photo, "_TILE", 8)
        tiled = realesrgan_photo._forward_tiled(model, tensor, 4)
    assert tiled.shape == whole.shape
    assert torch.allclose(tiled, whole, atol=1e-4)


def _video_state(tmp_path: Path, monkeypatch) -> None:
    torch.manual_seed(1)
    blob = tmp_path / "state.pth"
    torch.save({"params": SRVGGNetCompact(num_conv=16).state_dict()}, blob)
    _pin(monkeypatch, _VIDEO, blob.read_bytes())
    monkeypatch.setattr(
        "middleware.src.services.media.gif_upscale.policy._download",
        lambda _url, destination, _progress=None: destination.write_bytes(blob.read_bytes()),
    )


def test_on_demand_upscale_fetches_then_runs(tmp_path, monkeypatch) -> None:
    cache = _isolate(monkeypatch, tmp_path, "on_demand")
    _video_state(tmp_path, monkeypatch)
    _no_lease(monkeypatch)
    frame = np.random.default_rng(0).random((3, 5, 4)).astype(np.float32)
    out = get_algorithm("realesrgan-animevideov3").upscale([frame], 4.0, {})
    assert (cache / _VIDEO).is_file()
    assert out[0].shape == (12, 20, 4)
    assert np.isfinite(out[0]).all()


def _gif(path: Path, sizes: tuple[int, int], frames: int) -> None:
    width, height = sizes
    images = []
    for index in range(frames):
        image = Image.new("P", (width, height), 0)
        image.putpalette([0, 0, 0, 200, 40, 40, 40, 200, 40, 40, 40, 200] + [0] * (256 - 4) * 3)
        for y in range(height):
            for x in range(width):
                image.putpixel((x, y), 0 if (x == 0 and y == 0) else 1 + (x + y + index) % 3)
        images.append(image)
    durations = [30, 70, 120][:frames]
    images[0].save(
        path,
        save_all=True,
        append_images=images[1:],
        duration=durations if frames > 1 else durations[0],
        loop=3,
        transparency=0,
        disposal=[2, 1, 2][:frames] if frames > 1 else 2,
    )


@pytest.mark.parametrize(("sizes", "frames"), [((5, 3), 3), ((7, 1), 1)])
def test_resample_gif_through_animevideov3(tmp_path, monkeypatch, sizes, frames) -> None:
    from middleware.src.services.media.gif_upscale.pipeline import resample_gif

    _isolate(monkeypatch, tmp_path, "on_demand")
    _video_state(tmp_path, monkeypatch)
    _no_lease(monkeypatch)
    source = tmp_path / "in.gif"
    output = tmp_path / "out.gif"
    _gif(source, sizes, frames)
    result = resample_gif(
        str(source), str(output), {"mode": "factor", "factor": 4, "algorithm": "realesrgan-animevideov3"}
    )
    assert result["success"] is True, result
    with Image.open(output) as gif:
        assert gif.size == (sizes[0] * 4, sizes[1] * 4)
        assert getattr(gif, "n_frames", 1) == frames
        if frames > 1:
            assert gif.info.get("loop") == 3
        durations = []
        for index in range(frames):
            gif.seek(index)
            durations.append(gif.info.get("duration"))
            rgba = gif.convert("RGBA")
            assert rgba.getpixel((0, 0))[3] == 0
            assert rgba.getpixel((3, 3))[3] == 0
            assert rgba.getpixel((4, 0))[3] == 255
            assert rgba.getpixel((sizes[0] * 4 - 1, sizes[1] * 4 - 1))[3] == 255
    assert durations == [30, 70, 120][:frames]


_REAL = {
    "RealESRGAN_x4plus.pth": lambda: RRDBNet(num_feat=64, num_block=23, num_grow_ch=32),
    "RealESRGAN_x2plus.pth": lambda: RRDBNetX2(),
    "realesr-general-x4v3.pth": lambda: SRVGGNetCompact(num_conv=32),
    _VIDEO: lambda: SRVGGNetCompact(num_conv=16),
    "RealESRGAN_x4plus_anime_6B.pth": lambda: RRDBNet(num_feat=64, num_block=6, num_grow_ch=32),
}


@pytest.mark.parametrize("filename", sorted(_REAL))
def test_real_pinned_file_strict_loads(filename) -> None:
    path = Path.home() / ".cache" / "image-toolkit" / "gif-upscale" / filename
    if not path.is_file():
        pytest.skip(f"{filename} is not cached")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == WEIGHTS[filename].sha256
    blob = torch.load(path, map_location="cpu")
    state = blob.get("params_ema", blob.get("params", blob))
    loaded = _REAL[filename]().load_state_dict(state, strict=True)
    assert loaded.missing_keys == [] and loaded.unexpected_keys == []


class _Response:
    def __init__(self, payload: bytes, chunk: int) -> None:
        self._payload, self._chunk = payload, chunk
        self.headers = {"Content-Length": str(len(payload))}

    def read(self, _size: int) -> bytes:
        head, self._payload = self._payload[: self._chunk], self._payload[self._chunk :]
        return head

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        return None


def _fake_urlopen(monkeypatch, payload: bytes, seen: dict) -> None:
    def urlopen(url, timeout=None):
        seen["timeout"] = timeout
        return _Response(payload, 3)

    monkeypatch.setattr("urllib.request.urlopen", urlopen)


def test_download_streams_with_a_timeout_and_reports_bytes(tmp_path, monkeypatch) -> None:
    payload = b"0123456789"
    seen: dict = {}
    _fake_urlopen(monkeypatch, payload, seen)
    ticks: list[tuple[int, int]] = []
    digest = hashlib.sha256(payload).hexdigest()
    path = ensure_weight(
        "m.pth",
        digest,
        "https://example.invalid/m",
        "on_demand",
        cache=tmp_path,
        progress=lambda d, t: ticks.append((d, t)),
    )
    assert path.read_bytes() == payload
    assert seen["timeout"] == policy.DOWNLOAD_TIMEOUT_S > 0
    assert ticks == [(3, 10), (6, 10), (9, 10), (10, 10)]


def test_cancel_between_chunks_leaves_nothing_behind(tmp_path, monkeypatch) -> None:
    _fake_urlopen(monkeypatch, b"0123456789", {})

    def cancel(done: int, _total: int) -> None:
        if done >= 6:
            raise ResampleCancelled

    with pytest.raises(ResampleCancelled):
        ensure_weight("m.pth", "0" * 64, "https://example.invalid/m", "on_demand", cache=tmp_path, progress=cancel)
    assert list(tmp_path.iterdir()) == []


def test_stalled_download_is_a_weight_error_and_frees_the_lock(tmp_path, monkeypatch) -> None:
    def stalled(url, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr("urllib.request.urlopen", stalled)
    with pytest.raises(WeightUnavailable, match="timed out"):
        ensure_weight("m.pth", "0" * 64, "https://example.invalid/m", "on_demand", cache=tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert policy._lock_for(tmp_path / "m.pth").acquire(blocking=False)
    policy._lock_for(tmp_path / "m.pth").release()


def test_waiting_on_another_download_can_be_cancelled(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(policy, "_LOCK_POLL_S", 0.01)
    lock = policy._lock_for(tmp_path / "m.pth")
    lock.acquire()
    try:
        polls: list[int] = []

        def cancel(_done: int, _total: int) -> None:
            polls.append(1)
            raise ResampleCancelled

        with pytest.raises(ResampleCancelled):
            ensure_weight("m.pth", "0" * 64, "https://example.invalid/m", "on_demand", cache=tmp_path, progress=cancel)
        assert polls == [1]
    finally:
        lock.release()


def test_on_demand_upscale_download_honours_the_job_cancel(tmp_path, monkeypatch) -> None:
    cache = _isolate(monkeypatch, tmp_path, "on_demand")
    _pin(monkeypatch, _VIDEO, b"never finishes")
    _fake_urlopen(monkeypatch, b"never finishes", {})
    _no_lease(monkeypatch)
    stages: list[tuple[str, int, int]] = []

    def progress(stage: str, done: int, total: int) -> None:
        stages.append((stage, done, total))
        raise ResampleCancelled

    frame = np.zeros((3, 5, 4), np.float32)
    with pytest.raises(ResampleCancelled):
        get_algorithm("realesrgan-animevideov3").upscale([frame, frame], 4.0, {"params": {"progress": progress}})
    assert stages == [("scale", 0, 2)]
    assert not cache.exists() or list(cache.iterdir()) == []
