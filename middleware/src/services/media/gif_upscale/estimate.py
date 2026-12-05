"""Pre-flight estimate for one GIF resample (C2, #1160, D10, D17, D21).

Times a few frames on CPU and projects the rest. It does not run a GPU
kernel, and it refuses algorithms that need one. When the job would use a
GPU, the path says the CPU sample is an upper bound and that admission is
provisional. Palette is one quantize of the timed frames, projected to
``min(16, frame count)`` frames. It does not stride through the clip.
The first indexed frame's time is kept once, because balanced and fast
build their palette table there.

``workers`` above 1 with batch multi-core (the Sampler "Multi-core
processing" checkbox) warns, because decode and encode can each use that
many processes (D10).
"""

from __future__ import annotations

import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from middleware.src.services.media.gif_upscale.base import AlgorithmError, ResampleCancelled
from middleware.src.services.media.gif_upscale.encode import IndexedGifWriter, _shared_palette, index_frame
from middleware.src.services.media.gif_upscale.io import iter_gif_frames
from middleware.src.services.media.gif_upscale.job_settings import with_job_settings
from middleware.src.services.media.gif_upscale.parallel_decode import scan_gif
from middleware.src.services.media.gif_upscale.pipeline import (
    _one_frame,
    _prepare_scale,
    _resolve_auto,
    _uint8,
    _workers,
)
from middleware.src.services.media.gif_upscale.registry import get_algorithm

_STAGES = ("decode", "palette", "scale", "index", "lzw")
_DEFAULT_SAMPLE = 4
_MAX_SAMPLE = 8
_PALETTE_CAP = 16
_GPU_ALGORITHM = "lanczos3-dering"
_PROJECTION_NOTE = (
    "Linear projection: later frames are assumed to cost the same as the timed sample. "
    "Palette is one quantize, scaled from the timed strip to min(16, frame count) frames. "
    "This is not a measured full-job time."
)

DeviceProbe = Callable[[], tuple[bool, str]]
_SCRATCH_ROOT = Path.home() / "Downloads" / "Data" / "Tests" / "gif-estimate"
_PROVISIONAL = "Admission is provisional and is not a lease."


@dataclass(frozen=True)
class GifEstimate:
    """Projected job. ``measured_s`` is the timed sample; ``projected_s`` is the full clip."""

    frame_count: int
    sample_frames: int
    src_w: int
    src_h: int
    dst_w: int
    dst_h: int
    device: str
    timed_device: str
    path: str
    measured_s: dict[str, float]
    projected_s: dict[str, float]
    index_setup_s: float
    total_s: float
    warning: str | None
    notes: tuple[str, ...]
    workers: int
    use_multicore: bool


def workers_batch_warning(workers: int, use_multicore: bool) -> str | None:
    """Warn when intra-file workers and batch multi-core would run together (D10).

    A value that is not an integer at least 1 is treated as 1, matching the
    resample path, so it does not warn.
    """
    count = _workers({"workers": workers})
    if count <= 1 or not use_multicore:
        return None
    return (
        f"workers={count} with batch multi-core: decode and encode can use up to "
        f"{count * 2} processes on top of the batch pool (D10)."
    )


def usable_gif_gpu(
    probe: DeviceProbe | None = None,
    *,
    params: dict[str, Any] | None = None,
    arbiter: Any | None = None,
) -> tuple[bool, str]:
    """Whether this request has a card, and the label the job would use.

    The label respects the allow-list, current holders, and a pinned device.
    Without ``arbiter`` or ``params["gpu_arbiter"]`` it reads the process
    lease (``comfy_matrix.gpu_lease``), the one the job acquires on. It does
    not acquire or attach a device table. It is a projection, not a lease:
    admission is provisional. ``probe`` is for tests. The default probe may
    initialize CUDA and must not be called from a test. This function does
    not run a resample kernel.
    """
    usable, label, _reason = _classify_gpu(probe, params, arbiter)
    return usable, label


def _default_gpu_probe() -> tuple[bool, str]:
    """Ask whether CUDA is available. May initialize CUDA. Does not launch a kernel."""
    try:
        import torch
    except ImportError:
        return False, "cpu"
    cuda = getattr(torch, "cuda", None)
    if cuda is None or not bool(cuda.is_available()):
        return False, "cpu"
    if int(cuda.device_count()) < 1:
        return False, "cpu"
    return True, "cuda:0"


def _device_index(text: object) -> int | None:
    requested = str(text or "").strip().lower()
    if requested.startswith("cuda:"):
        tail = requested.split(":", 1)[1]
        return int(tail) if tail.isdigit() else None
    if requested.isdigit():
        return int(requested)
    return None


def _shared_lease() -> Any | None:
    """The process lease, or None when it cannot be imported."""
    try:
        from middleware.src.comfy_matrix import gpu_lease
    except Exception:
        return None
    return gpu_lease


def _arbiter_of(params: dict[str, Any], arbiter: Any | None) -> Any | None:
    if arbiter is not None:
        return arbiter
    named = params.get("gpu_arbiter")
    if named is not None and hasattr(named, "snapshot"):
        return named
    return _shared_lease()


def _configured_indexes(arbiter: Any | None) -> list[int] | None:
    if arbiter is None:
        return None
    listed = getattr(arbiter, "device_indexes", None)
    if callable(listed):
        values = listed()
        if values:
            return [int(index) for index in values]
    slots = getattr(arbiter, "_slots", None)
    if slots:
        return [int(slot.index) for slot in slots]
    return None


def _arbiter_allow(arbiter: Any | None) -> set[int] | None:
    if arbiter is None:
        return None
    # The public method returns None on a lease without a table. The private
    # one asserts there, which used to read as an empty allow-list.
    method = getattr(arbiter, "allow_indexes", None)
    if not callable(method):
        method = getattr(arbiter, "_allow_indexes", None)
    if callable(method):
        try:
            values = method()
        except Exception:
            return set()
        if values is None:
            return None
        if isinstance(values, str):
            return set()
        return {int(index) for index in values}
    raw = getattr(arbiter, "_allow_devices", None)
    if raw is None:
        return None
    return {int(index) for index in raw}


def _held_indexes(arbiter: Any | None) -> dict[int, str]:
    if arbiter is None or not hasattr(arbiter, "snapshot"):
        return {}
    held = getattr(arbiter.snapshot(), "held_devices", ()) or ()
    return {int(index): str(owner) for index, owner in held}


def _legacy_holder(arbiter: Any | None) -> str | None:
    """Owner of a lease that has no device table yet.

    That lease is one mutex for every card, so the job's acquire fails while
    anyone holds it. With a table, ``held_devices`` names the holders instead.
    """
    if arbiter is None or not hasattr(arbiter, "snapshot"):
        return None
    indexes = getattr(arbiter, "device_indexes", None)
    if callable(indexes) and indexes() is not None:
        return None
    snapshot = arbiter.snapshot()
    if getattr(snapshot, "held_devices", ()):
        return None
    owner = getattr(snapshot, "owner", None)
    return None if owner is None else str(owner)


def _request_allow(params: dict[str, Any]) -> set[int] | None | str:
    raw = params.get("allow_devices")
    if not isinstance(raw, (list, tuple)) or not raw:
        return None
    try:
        return {int(index) for index in raw}
    except (TypeError, ValueError):
        return "invalid"


def _classify_gpu(
    probe: DeviceProbe | None,
    params: dict[str, Any] | None,
    arbiter: Any | None,
) -> tuple[bool, str, str]:
    request = params or {}
    if str(request.get("device") or "").strip().lower() == "cpu":
        return False, "cpu", "the request asked for cpu"
    chosen = probe if probe is not None else _default_gpu_probe
    usable, label = chosen()
    if not usable:
        return False, "cpu", "no usable GPU; fell back to cpu"
    active = _arbiter_of(request, arbiter)
    holder = _legacy_holder(active)
    if holder is not None:
        return False, "cpu", f"GPU admission is held by {holder}."
    visible = _configured_indexes(active)
    if visible is None:
        seen = _device_index(label)
        visible = [] if seen is None else [seen]
    allowed = _arbiter_allow(active)
    if allowed is not None:
        visible = [index for index in visible if index in allowed]
    wanted = _request_allow(request)
    if wanted == "invalid":
        return False, "cpu", "allow_devices is not a list of device indexes."
    if isinstance(wanted, set):
        visible = [index for index in visible if index in wanted]
    held = _held_indexes(active)
    pinned = _device_index(request.get("device"))
    if pinned is not None:
        if pinned not in visible:
            return False, "cpu", f"pinned cuda:{pinned} is not an allowed visible card."
        owner = held.get(pinned)
        if owner is not None:
            return False, "cpu", f"pinned cuda:{pinned} is held by {owner}."
        return True, f"cuda:{pinned}", f"Projected cuda:{pinned}."
    free = [index for index in visible if index not in held]
    if not free:
        if held:
            names = ", ".join(f"cuda:{index} held by {owner}" for index, owner in sorted(held.items()))
            return False, "cpu", f"every visible card is held ({names})."
        return False, "cpu", "no card is left in the allow-list."
    preferred = _device_index(label)
    chosen_index = preferred if preferred in free else free[0]
    return True, f"cuda:{chosen_index}", f"Projected cuda:{chosen_index}."


def _scratch_workspace(scratch_dir: str | Path | None) -> Path:
    parent = _SCRATCH_ROOT if scratch_dir is None else Path(scratch_dir)
    parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="gif-estimate-", dir=parent))


def estimate_gif_job(
    input_path: str,
    params: dict[str, Any] | None = None,
    *,
    sample_frames: int = _DEFAULT_SAMPLE,
    use_multicore: bool = False,
    device_probe: DeviceProbe | None = None,
    scratch_dir: str | Path | None = None,
    settings_service: Any | None = None,
) -> GifEstimate:
    """Time ``sample_frames`` (at most 8) and project decode, palette, scale, index, and LZW.

    ``progress`` in ``params`` is called as ``(stage, done, total)``. If it
    raises ``ResampleCancelled``, that exception propagates and the scratch
    GIF is removed. Settings fill only keys the request left out.
    """
    if sample_frames < 1:
        raise ValueError("sample_frames must be at least 1")
    request = with_job_settings(dict(params or {}), settings_service)
    # Time the backend auto would run, not a registry lookup of "auto".
    request = _resolve_auto(input_path, request, "gif")
    algorithm_preview = str(request.get("algorithm") or "lanczos").strip().lower()
    if get_algorithm(algorithm_preview).spec.needs_gpu:
        raise AlgorithmError(
            f"{algorithm_preview} is not estimated here. This pre-flight only times algorithms that run on CPU."
        )
    progress = request.get("progress")
    info, records = _scan(input_path)
    frame_count = len(records)
    if frame_count < 1:
        raise AlgorithmError("GIF has no frames.")
    sample = min(int(sample_frames), frame_count, _MAX_SAMPLE)
    workers = _workers(request)
    device, device_note = _job_device(request, device_probe)
    _report(progress, "estimate", 0, frame_count)

    measured = {stage: 0.0 for stage in _STAGES}
    decoded, measured["decode"] = _decode_sample(input_path, sample, progress, frame_count)
    if len(decoded) != sample:
        raise AlgorithmError(f"GIF decode returned {len(decoded)} frames; the header said {frame_count}.")

    registered, _scale, width, height, algorithm_id = _prepare_scale(request, "gif", info.width, info.height)
    opts = {
        "size": (width, height),
        "scale": float(_scale),
        "params": {key: value for key, value in request.items() if key != "progress"},
    }
    scaled = _scale_sample(decoded, registered, _scale, opts, algorithm_id, progress, frame_count)
    measured["scale"] = scaled[1]
    rgba = scaled[0]
    transparent = any(int(frame[:, :, 3].min()) < 128 for frame in rgba)
    colors = 255 if transparent else 256
    palette_mode = str(request.get("palette_mode") or "mediancut")
    started = time.perf_counter()
    palette = _shared_palette(rgba, colors, palette_mode)
    measured["palette"] = time.perf_counter() - started
    if transparent:
        palette = np.vstack([np.zeros((1, 3), dtype=np.float32), palette])

    quality = str(request.get("quality") or "balanced")
    dither = str(request.get("dither") or "ordered")
    indexed, index_setup, index_rest = _index_sample(
        rgba, palette, transparent, dither, quality, progress, frame_count, sample
    )
    measured["index"] = index_setup + index_rest
    measured["lzw"] = _time_lzw(
        indexed, decoded, width, height, palette, info.loop, transparent, scratch_dir, progress, frame_count
    )

    frame_ratio = frame_count / sample
    palette_target = min(_PALETTE_CAP, frame_count)
    palette_ratio = palette_target / sample
    projected = {stage: measured[stage] * frame_ratio for stage in _STAGES}
    projected["palette"] = measured["palette"] * palette_ratio
    projected["index"] = _project_index(index_setup, index_rest, sample, frame_count)
    warning = workers_batch_warning(workers, use_multicore)
    notes = _notes(device, device_note, workers, frame_ratio, palette_ratio, palette_target, sample)
    path = _path_text(algorithm_id, sample, frame_count, device, workers, bool(use_multicore), device != "cpu")
    return GifEstimate(
        frame_count=frame_count,
        sample_frames=sample,
        src_w=int(info.width),
        src_h=int(info.height),
        dst_w=int(width),
        dst_h=int(height),
        device=device,
        timed_device="cpu",
        path=path,
        measured_s=measured,
        projected_s=projected,
        index_setup_s=index_setup,
        total_s=sum(projected.values()),
        warning=warning,
        notes=notes,
        workers=workers,
        use_multicore=bool(use_multicore),
    )


def _scan(input_path: str):
    try:
        return scan_gif(input_path)
    except ValueError as exc:
        raise AlgorithmError(str(exc)) from exc


def _report(progress: Any, stage: str, done: int, total: int) -> None:
    if progress is None:
        return
    progress(stage, int(done), int(total))


def _decode_sample(
    input_path: str, sample: int, progress: Any, frame_count: int
) -> tuple[list[tuple[np.ndarray, int, int]], float]:
    frames: list[tuple[np.ndarray, int, int]] = []
    source = iter_gif_frames(input_path)
    started = time.perf_counter()
    try:
        for index in range(sample):
            try:
                frames.append(next(source))
            except StopIteration:
                break
            _report(progress, "estimate", index + 1, frame_count)
    finally:
        close = getattr(source, "close", None)
        if callable(close):
            close()
    return frames, time.perf_counter() - started


def _scale_sample(decoded, registered, scale: float, opts: dict[str, Any], algorithm_id: str, progress, frame_count):
    started = time.perf_counter()
    rgba = []
    for index, (frame, _duration, _loop) in enumerate(decoded):
        rgba.append(_uint8(_one_frame(registered, frame.astype(np.float32) / 255.0, scale, opts, algorithm_id)))
        _report(progress, "scale", index + 1, frame_count)
    return rgba, time.perf_counter() - started


def _index_sample(rgba, palette, transparent, dither, quality, progress, frame_count, sample):
    """Time the first frame apart from the rest.

    Balanced and fast build a palette table on the first call. That cost is
    once per clip, so the projection must not multiply it by the frame count.
    """
    indexed = []
    started = time.perf_counter()
    indexed.append(index_frame(rgba[0], palette, transparent=transparent, dither=dither, quality=quality))
    setup = time.perf_counter() - started
    _report(progress, "index", 1, frame_count)
    started = time.perf_counter()
    for offset, frame in enumerate(rgba[1:], start=2):
        indexed.append(index_frame(frame, palette, transparent=transparent, dither=dither, quality=quality))
        _report(progress, "index", offset, frame_count)
    rest = time.perf_counter() - started
    _report(progress, "estimate", sample, frame_count)
    return indexed, setup, rest


def _project_index(setup: float, rest: float, sample: int, frame_count: int) -> float:
    if sample <= 1:
        # The one-time table is inside the only sample, so this index number is high.
        return setup * frame_count
    per_frame = rest / (sample - 1)
    return setup + per_frame * (frame_count - 1)


def _time_lzw(indexed, decoded, width, height, palette, loop, transparent, scratch_dir, progress, frame_count) -> float:
    directory = _scratch_workspace(scratch_dir)
    try:
        return _write_lzw(indexed, decoded, width, height, palette, loop, transparent, directory, progress, frame_count)
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _write_lzw(
    indexed, decoded, width, height, palette, loop, transparent, directory: Path, progress, frame_count
) -> float:
    path = directory / "gif-estimate-lzw.gif"
    writer = IndexedGifWriter(str(path), width, height, palette, int(loop), transparent=transparent, workers=1)
    started = time.perf_counter()
    try:
        for offset, (index, (_frame, duration, _loop)) in enumerate(zip(indexed, decoded, strict=True), start=1):
            writer.add_frame(index, int(duration))
            _report(progress, "lzw", offset, frame_count)
    finally:
        writer.close()
        path.unlink(missing_ok=True)
    return time.perf_counter() - started


def _job_device(params: dict[str, Any], probe: DeviceProbe | None) -> tuple[str, str]:
    requested = str(params.get("device") or "").strip().lower()
    algorithm = str(params.get("algorithm") or "lanczos").strip().lower()
    encoder = str(params.get("encoder") or "temporal").strip().lower()
    if requested == "cpu":
        return "cpu", "the request asked for cpu"
    if algorithm != _GPU_ALGORITHM or encoder != "temporal":
        return "cpu", f"{algorithm}/{encoder} runs on cpu"
    usable, label, reason = _classify_gpu(probe, params, None)
    if not usable:
        if "fell back to cpu" in reason:
            return "cpu", f"{reason} {_PROVISIONAL}"
        return "cpu", f"{reason} Fell back to cpu. {_PROVISIONAL}"
    return label, f"{reason} {_PROVISIONAL} The sample did not time that card."


def _notes(device, device_note, workers, frame_ratio, palette_ratio, palette_target, sample) -> tuple[str, ...]:
    notes = [
        _PROJECTION_NOTE,
        (
            f"Frame stages use ratio {frame_ratio:.6g} (frame count / sample). "
            f"Palette uses ratio {palette_ratio:.6g} ({palette_target} / {sample})."
        ),
        device_note,
    ]
    if device != "cpu":
        notes.append(f"Timed on CPU. The job would use {device}, so this total is an upper bound, not a GPU time.")
    if workers > 1:
        notes.append(
            f"Decode and LZW were timed in this process. workers={workers} can run up to "
            f"{workers * 2} processes, so those stages may finish sooner than this projection."
        )
    return tuple(notes)


def _path_text(algorithm, sample, frame_count, device, workers, use_multicore, gpu_job: bool) -> str:
    bound = "; CPU sample is an upper bound" if gpu_job else ""
    multicore = "on" if use_multicore else "off"
    return (
        f"timed cpu {algorithm} on {sample} of {frame_count} frames; "
        f"job would use {device}{bound}; workers={workers}; batch multi-core {multicore}"
    )


__all__ = [
    "GifEstimate",
    "ResampleCancelled",
    "estimate_gif_job",
    "usable_gif_gpu",
    "workers_batch_warning",
]
