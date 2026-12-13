"""Run one GIF through the selected registry backend and the palette writer."""

from __future__ import annotations

import contextlib
import time
from pathlib import Path
from typing import Any

import numpy as np

from middleware.src.services.media.gif_upscale.base import AlgorithmError, ResampleCancelled
from middleware.src.services.media.gif_upscale.classical._resize import NOTE_KEYS
from middleware.src.services.media.gif_upscale.encode import PALETTE_MODES, open_animation_writer
from middleware.src.services.media.gif_upscale.io import GifClip, decode_gif, iter_gif_frames
from middleware.src.services.media.gif_upscale.job_settings import with_job_settings
from middleware.src.services.media.gif_upscale.registry import get_algorithm, list_algorithms
from middleware.src.services.media.gif_upscale.temporal import FlickerFilter, reduce_flicker, temporal_mode
from middleware.src.services.media.gif_upscale.threads import job_thread_limits, ordered_map

__all__ = ["ResampleCancelled", "list_algorithms", "resample_gif", "resample_still"]


def resample_gif(input_path: str, output_path: str, params: dict[str, Any]) -> dict[str, Any]:
    """Raises ResampleCancelled when ``params["progress"]`` raises it. The partial output is removed."""
    params = with_job_settings(params)
    with job_thread_limits(_workers(params)):
        return _resample_gif(input_path, output_path, params)


def _resample_gif(input_path: str, output_path: str, params: dict[str, Any]) -> dict[str, Any]:
    progress = params.get("progress")
    try:
        _report(progress, "decode", 0, 1)
        temporal_mode(params)
        params = _resolve_auto(input_path, params, "gif")
        if _needs_stream(input_path, params):
            return _resample_gif_stream(input_path, output_path, params, progress)
        timings = _stage_timings()
        started = time.perf_counter()
        clip = _decode_clip(input_path, params)
        _tick(timings, "decode", started)
        _report(progress, "decode", 1, 1)
        algorithm_id = str(params.get("algorithm") or "lanczos").strip().lower()
        chosen_encoder = str(params.get("encoder") or "temporal").strip().lower()
        palette_mode = _palette_mode(params)
        reduced = _reduced_palette_mode(params)
        # The fused GPU path quantizes the scaled frames. A reduced palette is built
        # from unscaled pixels, so that path would ignore the setting.
        if reduced == "off" and algorithm_id == "lanczos3-dering" and chosen_encoder == "temporal":
            gpu_res = _resample_gif_in_memory_gpu(clip, output_path, params, timings, progress)
            if gpu_res is not None:
                return gpu_res
        started = time.perf_counter()
        frames = [frame.astype(np.float32) / 255.0 for frame in clip.frames]
        scaled, width, height, algorithm_id, opts = _scale_frames(frames, params, "gif")
        if "_gpu_fallback" in params:
            opts["_gpu_fallback"] = params["_gpu_fallback"]
        scaled = reduce_flicker(frames, scaled, temporal_mode(params))
        _tick(timings, "scale", started)
        if reduced != "off":
            return _resample_gif_reduced(
                input_path,
                output_path,
                params,
                clip,
                scaled,
                width,
                height,
                algorithm_id,
                opts,
                timings,
                progress,
                palette_mode,
                chosen_encoder,
                reduced,
            )
        _report(progress, "encode", 0, 1)
        encoder_notes: list[str] = []
        try:
            writer = open_animation_writer(
                "gif",
                output_path,
                clip.loop,
                encoder=chosen_encoder,
                dither=str(params.get("dither") or "ordered"),
                quality=str(params.get("quality") or "balanced"),
                palette_mode=palette_mode,
                progress=progress,
                timings=timings,
                notes=encoder_notes,
                workers=_workers(params),
            )
            for frame, duration in zip(scaled, clip.durations, strict=True):
                writer.add_frame(frame, duration)
            encoder = writer.close()
        except ResampleCancelled:
            Path(output_path).unlink(missing_ok=True)
            raise
        _report(progress, "encode", 1, 1)
    except (AlgorithmError, OSError, ValueError) as exc:
        return {"success": False, "message": str(exc)}
    return _gif_success(
        width,
        height,
        output_path,
        encoder,
        timings,
        _path_record(opts, algorithm_id, _palette_label(encoder, palette_mode)),
        opts.get("_gpu_fallback"),
        encoder_notes + _notes(opts),
    )


def _resample_gif_in_memory_gpu(
    clip: Any,
    output_path: str,
    params: dict[str, Any],
    timings: dict[str, float],
    progress: Any,
) -> dict[str, Any] | None:
    """Run in-memory GIF scale + on-device dither and palette lookup on GPU when available."""
    from middleware.src.services.media.gif_upscale.gpu_schedule import acquire_gpu_sessions

    source_height, source_width = clip.frames[0].shape[:2]
    registered, scale, width, height, algorithm_id = _prepare_scale(params, "gif", source_width, source_height)
    opts: dict[str, Any] = {
        "size": (width, height),
        "params": {key: value for key, value in params.items() if key != "progress"},
    }
    sessions, fallback_reason = acquire_gpu_sessions(
        src_h=source_height,
        src_w=source_width,
        dst_h=height,
        dst_w=width,
        opts=opts,
        algorithm_id=algorithm_id,
    )
    if sessions:
        try:
            return _resample_gif_in_memory_scheduled(
                clip,
                sessions,
                output_path,
                params,
                opts,
                timings,
                progress,
                registered,
                scale,
                width,
                height,
                algorithm_id,
            )
        finally:
            for session in sessions:
                session.close()
    if fallback_reason:
        params["_gpu_fallback"] = fallback_reason
    return None


def resample_still(input_path: str, output_path: str, params: dict[str, Any]) -> dict[str, Any]:
    """Resize one still with the same registry entry a GIF would use, then save that format."""
    from PIL import Image

    progress = params.get("progress")
    try:
        _report(progress, "decode", 0, 1)
        params = _resolve_auto(input_path, params, "still")
        with Image.open(input_path) as image:
            frame = np.asarray(image.convert("RGBA")).astype(np.float32) / 255.0
        _report(progress, "decode", 1, 1)
        scaled, width, height, _algorithm_id, opts = _scale_frames([frame], params, "still")
        _report(progress, "encode", 0, 1)
        _save_still(scaled[0], output_path)
        _report(progress, "encode", 1, 1)
    except (AlgorithmError, OSError, ValueError) as exc:
        return {"success": False, "message": str(exc)}
    message = f"Wrote {width}x{height} {output_path}"
    result: dict[str, Any] = {"success": True, "message": message, "width": width, "height": height}
    notes = _notes(opts)
    route = [f"note={note}" for note in notes]
    if params.get("_auto_reason"):
        result["auto"] = params["_auto_reason"]
        route.insert(0, f"auto={params['_auto_reason']}")
    if route:
        result["message"] += f" ({', '.join(route)})"
    if notes:
        result["notes"] = notes
    return result


def _needs_stream(input_path: str, params: dict[str, Any]) -> bool:
    """Long clips cannot keep every scaled frame. 8327 frames at 2x is hundreds of GB."""
    from PIL import Image

    from middleware.src.services.media.gif_upscale.encode import STREAM_RGBA_BYTES

    with Image.open(input_path) as image:
        count = int(getattr(image, "n_frames", 1) or 1)
        width, height = _target_size(image.size, params)
    return count * width * height * 4 * 4 > STREAM_RGBA_BYTES


def _resample_gif_stream(
    input_path: str,
    output_path: str,
    params: dict[str, Any],
    progress: Any,
) -> dict[str, Any]:
    """Scale and write one frame (or GPU batch) at a time. The palette comes from a spread of frames."""
    from middleware.src.services.media.gif_upscale.encode import IndexedGifWriter, _shared_palette
    from middleware.src.services.media.gif_upscale.gpu_schedule import acquire_gpu_sessions

    timings = _stage_timings()
    _report(progress, "decode", 1, 1)
    started = time.perf_counter()
    source_width, source_height = _first_size(input_path)
    _tick(timings, "decode", started)
    prepared = _prepare_scale(params, "gif", source_width, source_height)
    registered, scale, width, height, algorithm_id = prepared
    if registered.spec.temporal:
        raise AlgorithmError(
            f"{algorithm_id} needs the whole clip at once, and this clip is too large to hold in memory; reduce clip size."
        )
    if registered.spec.needs_gpu:
        raise AlgorithmError(
            "Neural processing of streaming clips requires a prepared temporal inference session; reduce clip size."
        )
    # One opts dict for the clip. A later lane stores a plan and _scale_path on it.
    opts: dict[str, Any] = {
        "size": (width, height),
        "params": {key: value for key, value in params.items() if key != "progress"},
    }
    sessions, _fallback_reason = acquire_gpu_sessions(
        src_h=source_height,
        src_w=source_width,
        dst_h=height,
        dst_w=width,
        opts=opts,
        algorithm_id=algorithm_id,
    )
    temporal = temporal_mode(params)
    if sessions and temporal != "off":
        # The device scheduler fuses scale and index; the flow pass needs each scaled frame in order.
        for session in sessions:
            session.close()
        sessions = []
        opts["_temporal_note"] = "temporal pass streams on CPU; GPU lease released"
    if sessions:
        try:
            return _resample_gif_stream_scheduled(
                input_path,
                output_path,
                params,
                opts,
                timings,
                progress,
                registered,
                scale,
                width,
                height,
                algorithm_id,
                sessions,
            )
        finally:
            for session in sessions:
                session.close()
    samples, count, loop = _palette_samples(
        input_path,
        registered,
        scale,
        opts,
        algorithm_id,
        timings,
        progress,
        workers=_workers(params),
    )
    transparent = True
    colors = 255 if transparent else 256
    palette_mode = _palette_mode(params)
    dither = str(params.get("dither") or "ordered")
    quality = str(params.get("quality") or "balanced")
    _report(progress, "palette", 0, 1)
    started = time.perf_counter()
    palette = _shared_palette(samples, colors, palette_mode)
    _tick(timings, "palette", started)
    if transparent:
        palette = np.vstack([np.zeros((1, 3), dtype=np.float32), palette])
    del samples
    writer = IndexedGifWriter(
        output_path, width, height, palette, loop, transparent=transparent, workers=_workers(params)
    )
    index = _stream_indexer(palette, transparent, dither, quality, opts["size"])
    frame_job = _cpu_stream_job(registered, float(scale), opts, algorithm_id, None if temporal != "off" else index)
    cancelled = False
    decoded = None
    indexed_frames = None
    try:
        _report(progress, "scale_encode", 0, count)
        decoded = _frame_iter(input_path, params)
        indexed_frames = ordered_map(frame_job, _timed_frames(decoded, timings), _workers(params))
        results = indexed_frames
        if temporal != "off":
            results = _flicker_stream(indexed_frames, FlickerFilter(temporal), index)
        for seen, (indexed, duration, scale_s, index_s) in enumerate(results, start=1):
            # Summed per-frame seconds: with workers > 1 these exceed wall time.
            timings["scale"] += scale_s
            timings["index"] += index_s
            started = time.perf_counter()
            writer.add_frame(indexed, duration)
            _tick(timings, "lzw", started)
            _report(progress, "scale_encode", seen, count)
    except ResampleCancelled:
        cancelled = True
        raise
    finally:
        if indexed_frames is not None:
            indexed_frames.close()  # cancels queued frames and joins the frame threads
        if decoded is not None:
            decoded.close()  # stops the decode pool on cancel or error
        writer.close()
        if cancelled:
            Path(output_path).unlink(missing_ok=True)
    _report(progress, "encode", 1, 1)
    return _gif_success(
        width,
        height,
        output_path,
        "temporal",
        timings,
        _path_record(opts, algorithm_id, palette_mode),
        opts.get("_gpu_fallback"),
        _notes(opts, params, streamed=True),
    )


def _cpu_batch_fallback(
    registered: Any,
    scale: float,
    opts: dict[str, Any],
    algorithm_id: str,
    palette: np.ndarray | None,
    transparent: bool,
    dither: str,
    quality: str,
) -> Any:
    """Index or scale one failed GPU batch with the same CPU algorithm. Not a silent Lanczos swap."""

    def fallback(frames: Any, op: str) -> Any:
        if op == "index":
            from middleware.src.services.media.gif_upscale.encode import index_frame

            if palette is None:
                raise AlgorithmError("CPU palette index needs the shared palette.")
            indexed = [
                index_frame(frame, palette, transparent=transparent, dither=dither, quality=quality) for frame in frames
            ]
            return np.stack(indexed)
        scaled = [
            _uint8(_one_frame(registered, np.asarray(frame).astype(np.float32) / 255.0, scale, opts, algorithm_id))
            for frame in frames
        ]
        if op == "scale":
            return scaled
        return fallback(scaled, "index")

    return fallback


def _resample_gif_in_memory_scheduled(
    clip: Any,
    sessions: list[Any],
    output_path: str,
    params: dict[str, Any],
    opts: dict[str, Any],
    timings: dict[str, float],
    progress: Any,
    registered: Any,
    scale: float,
    width: int,
    height: int,
    algorithm_id: str,
) -> dict[str, Any]:
    """Same full-frame palette as the one-device path, but scale and index are stolen across devices."""
    from middleware.src.services.media.gif_upscale.encode import IndexedGifWriter, _shared_palette
    from middleware.src.services.media.gif_upscale.gpu_schedule import schedule_gif_frames

    total = len(clip.frames)
    palette_mode = _palette_mode(params)
    dither = str(params.get("dither") or "ordered")
    quality = str(params.get("quality") or "balanced")
    fallback = _cpu_batch_fallback(registered, scale, opts, algorithm_id, None, True, dither, quality)
    _report(progress, "scale", 0, total)
    scaled = schedule_gif_frames(
        sessions,
        clip.frames,
        clip.durations,
        op="scale",
        progress=progress,
        progress_stage="scale",
        timings=timings,
        opts=opts,
        cpu_fallback=fallback,
        close_sessions=False,
    )["frames"]
    started = time.perf_counter()
    scaled = reduce_flicker(clip.frames, scaled, temporal_mode(params))
    _tick(timings, "scale", started)
    transparent = any(int(frame[:, :, 3].min()) < 128 for frame in scaled)
    colors = 255 if transparent else 256
    _report(progress, "palette", 0, 1)
    started = time.perf_counter()
    palette = _shared_palette(scaled, colors, palette_mode)
    _tick(timings, "palette", started)
    if transparent:
        palette = np.vstack([np.zeros((1, 3), dtype=np.float32), palette])
    fallback = _cpu_batch_fallback(registered, scale, opts, algorithm_id, palette, transparent, dither, quality)
    live = [session for session in sessions if not getattr(session, "_closed", False)]
    _report(progress, "encode", 0, 1)
    writer = IndexedGifWriter(
        output_path, width, height, palette, clip.loop, transparent=transparent, workers=_workers(params)
    )
    cancelled = False
    try:
        schedule_gif_frames(
            live,
            scaled,
            clip.durations,
            writer,
            op="index",
            palette=palette,
            transparent=transparent,
            dither=dither,
            quality=quality,
            progress=progress,
            progress_stage="encode",
            timings=timings,
            opts=opts,
            cpu_fallback=fallback,
            close_sessions=False,
        )
    except ResampleCancelled:
        cancelled = True
        raise
    finally:
        writer.close()
        if cancelled:
            Path(output_path).unlink(missing_ok=True)
    _report(progress, "encode", 1, 1)
    return _gif_success(
        width,
        height,
        output_path,
        "temporal",
        timings,
        _path_record(opts, algorithm_id, palette_mode),
        opts.get("_gpu_fallback"),
        _notes(opts),
    )


def _resample_gif_stream_scheduled(
    input_path: str,
    output_path: str,
    params: dict[str, Any],
    opts: dict[str, Any],
    timings: dict[str, float],
    progress: Any,
    registered: Any,
    scale: float,
    width: int,
    height: int,
    algorithm_id: str,
    sessions: list[Any],
) -> dict[str, Any]:
    """Stream a long clip. One CPU palette, then whichever leased GPU is free."""
    from middleware.src.services.media.gif_upscale.encode import IndexedGifWriter, _shared_palette
    from middleware.src.services.media.gif_upscale.gpu_schedule import schedule_gif_frames

    sample_session = next((session for session in sessions if not getattr(session, "_closed", False)), None)
    samples, count, loop = _palette_samples(
        input_path,
        registered,
        scale,
        opts,
        algorithm_id,
        timings,
        progress,
        gpu_session=sample_session,
        workers=_workers(params),
    )
    live = [session for session in sessions if not getattr(session, "_closed", False)]
    transparent = True
    colors = 255 if transparent else 256
    palette_mode = _palette_mode(params)
    dither = str(params.get("dither") or "ordered")
    quality = str(params.get("quality") or "balanced")
    _report(progress, "palette", 0, 1)
    started = time.perf_counter()
    palette = _shared_palette(samples, colors, palette_mode)
    _tick(timings, "palette", started)
    if transparent:
        palette = np.vstack([np.zeros((1, 3), dtype=np.float32), palette])
    del samples
    fallback = _cpu_batch_fallback(registered, float(scale), opts, algorithm_id, palette, transparent, dither, quality)
    writer = IndexedGifWriter(
        output_path, width, height, palette, loop, transparent=transparent, workers=_workers(params)
    )
    cancelled = False
    try:
        _report(progress, "scale_encode", 0, count)

        def jobs() -> Any:
            with contextlib.closing(_frame_iter(input_path, params)) as decoded:
                for frame, duration, _frame_loop in decoded:
                    yield frame, duration

        schedule_gif_frames(
            live,
            jobs(),
            None,
            writer,
            total=count,
            op="scale_index",
            palette=palette,
            transparent=transparent,
            dither=dither,
            quality=quality,
            progress=progress,
            progress_stage="scale_encode",
            timings=timings,
            opts=opts,
            cpu_fallback=fallback,
            close_sessions=False,
        )
    except ResampleCancelled:
        cancelled = True
        raise
    finally:
        writer.close()
        if cancelled:
            Path(output_path).unlink(missing_ok=True)
    _report(progress, "encode", 1, 1)
    return _gif_success(
        width,
        height,
        output_path,
        "temporal",
        timings,
        _path_record(opts, algorithm_id, palette_mode),
        opts.get("_gpu_fallback"),
        _notes(opts, params, streamed=True),
    )


def _stream_indexer(palette: np.ndarray, transparent: bool, dither: str, quality: str, size: tuple[int, int]) -> Any:
    """Index one scaled frame against the shared palette. Safe to run on several threads at once."""
    from middleware.src.services.media.gif_upscale.encode import index_frame
    from middleware.src.services.media.gif_upscale.palette_index import _bayer_grid, build_palette_lut

    # Build the shared caches here: their eviction is not thread-safe.
    colors = palette[1:] if transparent else palette
    lut = build_palette_lut(colors) if str(quality).strip().lower() != "exact" else None
    _bayer_grid(size[1], size[0])

    def index(scaled: np.ndarray) -> np.ndarray:
        return index_frame(scaled, palette, transparent=transparent, dither=dither, quality=quality, lut=lut)

    return index


def _cpu_stream_job(registered: Any, scale: float, opts: dict[str, Any], algorithm_id: str, index: Any) -> Any:
    """Scale one decoded frame, and index it unless ``index`` is None. Thread-safe.

    Without ``index`` the job yields ``(source, scaled, duration, scale_s)`` for an
    in-order stage such as the flicker pass.
    """

    def job(item: tuple[np.ndarray, int, int]) -> tuple[Any, ...]:
        frame, duration, _loop = item
        started = time.perf_counter()
        scaled = _uint8(_one_frame(registered, frame.astype(np.float32) / 255.0, scale, opts, algorithm_id))
        scaled_at = time.perf_counter()
        if index is None:
            return frame, scaled, duration, scaled_at - started
        indexed = index(scaled)
        return indexed, duration, scaled_at - started, time.perf_counter() - scaled_at

    return job


def _flicker_stream(results: Any, flicker: FlickerFilter, index: Any) -> Any:
    """Smooth then index scaled frames in display order. Flicker time is booked as scale."""
    for frame, scaled, duration, scale_s in results:
        started = time.perf_counter()
        smoothed = flicker.step(frame, scaled)
        smoothed_at = time.perf_counter()
        indexed = index(smoothed)
        yield indexed, duration, scale_s + smoothed_at - started, time.perf_counter() - smoothed_at


def _first_size(input_path: str) -> tuple[int, int]:
    from PIL import Image

    with Image.open(input_path) as image:
        return image.size


def _resample_gif_reduced(
    input_path: str,
    output_path: str,
    params: dict[str, Any],
    clip: GifClip,
    scaled: list[np.ndarray],
    width: int,
    height: int,
    algorithm_id: str,
    opts: dict[str, Any],
    timings: dict[str, float],
    progress: Any,
    palette_mode: str,
    chosen_encoder: str,
    reduced: str,
) -> dict[str, Any]:
    """Index the scaled frames with a palette that did not come from those frames."""
    from middleware.src.services.media.gif_upscale.reduced_palette import (
        quantize_samples,
        samples_from_frames,
        write_indexed,
    )

    notes: list[str] = []
    if chosen_encoder != "temporal":
        notes.append(f"encoder {chosen_encoder} not used: reduced palette {reduced} needs the temporal writer")
    uint8 = [_uint8(frame) for frame in scaled]
    transparent = any(int(frame[:, :, 3].min()) < 128 for frame in uint8)
    _report(progress, "palette", 0, 1)
    started = time.perf_counter()
    samples = samples_from_frames(clip.frames, reduced, input_path)
    palette = quantize_samples(samples, palette_mode, transparent=transparent)
    _tick(timings, "palette", started)
    try:
        write_indexed(
            output_path,
            uint8,
            clip.durations,
            clip.loop,
            palette,
            transparent=transparent,
            dither=str(params.get("dither") or "ordered"),
            quality=str(params.get("quality") or "balanced"),
            workers=_workers(params),
            progress=progress,
            timings=timings,
        )
    except ResampleCancelled:
        Path(output_path).unlink(missing_ok=True)
        raise
    return _gif_success(
        width,
        height,
        output_path,
        "temporal",
        timings,
        _path_record(opts, algorithm_id, palette_mode),
        opts.get("_gpu_fallback"),
        notes,
    )


def _reduced_palette_mode(params: dict[str, Any]) -> str:
    from middleware.src.services.media.gif_upscale.reduced_palette import reduced_palette_mode

    return reduced_palette_mode(params)


def _palette_samples(
    input_path: str,
    registered: Any,
    scale: float,
    opts: dict,
    algorithm_id: str,
    timings: dict[str, float],
    progress: Any = None,
    gpu_session: Any = None,
    workers: int = 1,
) -> tuple[list[np.ndarray], int, int]:
    from PIL import Image

    from middleware.src.services.media.gif_upscale.reduced_palette import sample_indexes, source_sample

    mode = _reduced_palette_mode(opts.get("params") or {})
    started = time.perf_counter()
    with Image.open(input_path) as image:
        count = int(getattr(image, "n_frames", 1) or 1)
        loop = int(image.info.get("loop", 0) or 0)
    _tick(timings, "decode", started)
    if mode == "source":
        return [source_sample(input_path, progress)], count, loop
    if mode == "off":
        wanted = set(range(0, count, max(1, count // 16)))
        scale_samples = True
    else:
        wanted = sample_indexes(count, mode)
        scale_samples = False
    samples: list[np.ndarray] = []
    # Closing releases the decode pool as soon as the sample frames are in, or on cancel.
    decoded = contextlib.closing(_iter_rgba(input_path, workers))
    with decoded as frames_iter:
        _collect_samples(
            frames_iter,
            wanted,
            count,
            registered,
            scale,
            opts,
            algorithm_id,
            timings,
            progress,
            gpu_session,
            samples,
            scale_samples,
        )
    if not samples:
        raise AlgorithmError("GIF has no frames.")
    return samples, count, loop


def _collect_samples(
    frames_iter,
    wanted,
    count,
    registered,
    scale,
    opts,
    algorithm_id,
    timings,
    progress,
    gpu_session,
    samples,
    scale_samples=True,
):
    for index, (frame, _duration, _loop) in enumerate(_timed_frames(frames_iter, timings)):
        # Cancel has to land while the sample frames decode too; this scan can cross most of a long clip.
        _report(progress, "decode", index, count)
        if index not in wanted:
            continue
        if not scale_samples:
            samples.append(np.ascontiguousarray(frame))
            if len(samples) == len(wanted):
                break
            continue
        started = time.perf_counter()
        if gpu_session is not None:
            try:
                samples.extend(_gpu_sample(gpu_session, frame, opts))
                _tick(timings, "scale", started)
            except Exception as exc:
                gpu_session.close()
                gpu_session = None
                opts["_device"] = "cpu"
                _add_gpu_note(opts, f"GPU sample scale failed ({exc}); fell back to CPU")
                scaled = _one_frame(registered, frame.astype(np.float32) / 255.0, scale, opts, algorithm_id)
                _tick(timings, "scale", started)
                samples.append(_uint8(scaled))
        else:
            scaled = _one_frame(registered, frame.astype(np.float32) / 255.0, scale, opts, algorithm_id)
            _tick(timings, "scale", started)
            samples.append(_uint8(scaled))
        if len(samples) == len(wanted):
            break


def _gpu_sample(session: Any, frame: np.ndarray, opts: dict[str, Any]) -> list[np.ndarray]:
    """Scale one palette sample on the card. An OOM frees the cache and retries once.

    Same rule as the scheduler (#1172): only a second OOM at batch size 1 retires the card,
    so one spike during sampling does not send a long clip to the CPU.
    """
    from middleware.src.services.media.gif_upscale.gpu_schedule import (
        _device_label,
        _free_session_cache,
        _is_cuda_oom,
    )

    try:
        return session.scale_batch_uint8([frame])
    except Exception as exc:
        if not _is_cuda_oom(exc):
            raise
    _free_session_cache(session)
    label = _device_label(session)
    _add_gpu_note(opts, f"{label} out of memory on a palette sample and retried on {label}")
    return session.scale_batch_uint8([frame])


def _add_gpu_note(opts: dict[str, Any], note: str) -> None:
    previous = opts.get("_gpu_fallback")
    if not isinstance(previous, str) or not previous:
        opts["_gpu_fallback"] = note
    elif note not in previous.split("; "):
        opts["_gpu_fallback"] = f"{previous}; {note}"


def _iter_rgba(input_path: str, workers: int = 1):
    if workers > 1:
        from middleware.src.services.media.gif_upscale.parallel_decode import iter_gif_frames_parallel

        return iter_gif_frames_parallel(input_path, workers)
    return iter_gif_frames(input_path)


def _palette_mode(params: dict[str, Any]) -> str:
    """The shared-palette method: ``params["palette_mode"]``, else median cut. An unknown name raises."""
    mode = str(params.get("palette_mode") or "mediancut").strip().lower()
    if mode not in PALETTE_MODES:
        raise AlgorithmError(f"Unknown palette_mode {mode!r}; use mediancut or libimagequant.")
    return mode


def _palette_label(encoder: str, palette_mode: str) -> str:
    """gifski and the libimagequant encoder pick their own palette; the temporal writer used ``palette_mode``."""
    return encoder if encoder in ("gifski", "libimagequant") else palette_mode


def _notes(opts: dict[str, Any], params: dict[str, Any] | None = None, *, streamed: bool = False) -> list[str]:
    keys = (*NOTE_KEYS, "_temporal_note")
    notes = [opts[key] for key in keys if isinstance(opts.get(key), str) and opts[key]]
    encoder = str((params or {}).get("encoder") or "temporal").strip().lower()
    if streamed and encoder != "temporal":
        # The stream writer indexes one frame at a time; gifski and auto need the whole clip.
        notes.insert(0, f"encoder {encoder} not used: long clips stream through the temporal writer")
    return notes


def _workers(params: dict[str, Any]) -> int:
    """The global ``workers`` setting for one request; 1 keeps everything in this process and thread.

    Budget with N workers and no GPU: N decode processes and N encode processes with one native
    thread each, plus N frame threads here (scale and index) with cores // N native threads each
    (``threads.job_thread_limits``). A GPU job adds one scheduler thread per leased card.
    """
    try:
        return max(1, int(params.get("workers") or 1))
    except (TypeError, ValueError):
        return 1


def _frame_iter(input_path: str, params: dict[str, Any]):
    """Composited RGBA frames. ``workers`` above 1 decodes frames in parallel, in order."""
    return _iter_rgba(input_path, _workers(params))


def _decode_clip(input_path: str, params: dict[str, Any]) -> GifClip:
    workers = _workers(params)
    if workers <= 1:
        return decode_gif(input_path)
    frames: list[np.ndarray] = []
    durations: list[int] = []
    loop = 0
    with contextlib.closing(_iter_rgba(input_path, workers)) as decoded:
        for frame, duration, frame_loop in decoded:
            frames.append(frame)
            durations.append(duration)
            loop = frame_loop
    if not frames:
        raise ValueError("GIF has no frames.")
    return GifClip(frames, durations, loop)


def _one_frame(registered: Any, frame: np.ndarray, scale: float, opts: dict, algorithm_id: str) -> np.ndarray:
    one = registered.upscale([frame], scale, opts)
    if len(one) != 1:
        raise AlgorithmError(f"{algorithm_id} returned {len(one)} frames for 1 input.")
    return one[0]


def _uint8(frame: np.ndarray) -> np.ndarray:
    return np.clip(np.rint(np.asarray(frame) * 255.0), 0, 255).astype(np.uint8)


def _resolve_auto(input_path: str, params: dict[str, Any], container: str) -> dict[str, Any]:
    """Swap ``algorithm="auto"`` for a concrete id before any path reads it. Adds ``_auto_reason``."""
    from middleware.src.services.media.gif_upscale.auto import is_auto, sample_path_frames

    if not is_auto(params):
        return params
    frames = sample_path_frames(input_path, container)
    if not frames:
        raise AlgorithmError("GIF has no frames.")
    stream = container == "gif" and _needs_stream(input_path, params)
    return _auto_params(frames, params, container, stream)


def _auto_params(frames: list[np.ndarray], params: dict[str, Any], container: str, stream: bool) -> dict[str, Any]:
    from middleware.src.services.media.gif_upscale.auto import recommend

    source_height, source_width = np.asarray(frames[0]).shape[:2]
    width, height = _target_size((source_width, source_height), params)
    pick = recommend(frames, width, height, container=container, stream=stream, params=params)
    resolved = dict(params)
    resolved["algorithm"] = pick.algorithm_id
    resolved["_auto_reason"] = pick.reason
    return resolved


def _prepare_scale(params: dict[str, Any], container: str, source_width: int, source_height: int):
    algorithm_id = str(params.get("algorithm") or "lanczos").strip().lower()
    registered = get_algorithm(algorithm_id)
    if container not in registered.spec.containers:
        raise AlgorithmError(f"{algorithm_id} does not resample {container} images.")
    available, reason = registered.spec.available()
    if not available:
        raise AlgorithmError(reason or f"{algorithm_id} is unavailable.")
    width, height = _target_size((source_width, source_height), params)
    refusal = _scale_refusal(registered.spec, source_width, source_height, width, height)
    if refusal:
        raise AlgorithmError(refusal)
    return registered, width / source_width, width, height, algorithm_id


def _report(progress: Any, stage: str, done: int, total: int) -> None:
    if progress is None:
        return
    progress(stage, int(done), int(total))


_TIMING_STAGES = ("decode", "palette", "scale", "index", "lzw")


def _stage_timings() -> dict[str, float]:
    return {stage: 0.0 for stage in _TIMING_STAGES}


def _tick(timings: dict[str, float], stage: str, started: float) -> None:
    timings[stage] += time.perf_counter() - started


def _timed_frames(frames, timings: dict[str, float]):
    """Time spent pulling the next frame is decode. Work after the yield is not."""
    source = iter(frames)
    while True:
        started = time.perf_counter()
        try:
            frame = next(source)
        except StopIteration:
            _tick(timings, "decode", started)
            return
        _tick(timings, "decode", started)
        yield frame


def _device_note(opts: dict[str, Any]) -> str:
    for key in ("_device", "device"):
        note = opts.get(key)
        if isinstance(note, str) and note.strip():
            return note.strip()
    return "cpu"


def _path_record(opts: dict[str, Any], algorithm_id: str, palette_mode: str) -> dict[str, str]:
    kernel = opts.get("_scale_path")
    if not isinstance(kernel, str) or not kernel:
        kernel = algorithm_id
    record = {
        "device": _device_note(opts),
        "kernel": kernel,
        "palette_mode": palette_mode,
        "delta_mode": "off",
    }
    lease = opts.get("_gpu_lease")
    if isinstance(lease, str) and lease.strip():
        record["lease"] = lease.strip()
    # Only when on, so a plain job's record stays the four keys callers compare against.
    params = opts.get("params") or {}
    temporal = str(params.get("temporal") or "off").strip().lower()
    if temporal != "off":
        record["temporal"] = temporal
    auto_reason = params.get("_auto_reason")
    if isinstance(auto_reason, str) and auto_reason:
        record["auto"] = auto_reason
    reduced = str(params.get("reduced_palette") or "off").strip().lower()
    if reduced not in ("", "off"):
        record["reduced_palette"] = reduced
    return record


def _finish_message(
    width: int,
    height: int,
    output_path: str,
    path: dict[str, str],
    timings: dict[str, float],
    fallback_note: str | None = None,
    notes: list[str] | None = None,
) -> str:
    route = (
        f"device={path['device']}, kernel={path['kernel']}, palette={path['palette_mode']}, delta={path['delta_mode']}"
    )
    lease = path.get("lease")
    if lease:
        route = f"{route}, lease={lease}"
    for key in ("temporal", "auto"):
        if path.get(key):
            route = f"{route}, {key}={path[key]}"
    if path.get("reduced_palette"):
        route = f"{route}, reduced={path['reduced_palette']}"
    if fallback_note:
        route = f"{route}, fallback={fallback_note}"
    for note in notes or ():
        route = f"{route}, note={note}"
    stages = ", ".join(f"{stage} {timings[stage]:.3f}s" for stage in _TIMING_STAGES)
    return f"Wrote {width}x{height} {output_path} ({route}; {stages})"


def _gif_success(
    width: int,
    height: int,
    output_path: str,
    encoder: str,
    timings: dict[str, float],
    path: dict[str, str],
    fallback_note: str | None = None,
    notes: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "success": True,
        "message": _finish_message(width, height, output_path, path, timings, fallback_note, notes),
        "width": width,
        "height": height,
        "encoder": encoder,
        "timings": timings,
        "path": path,
        "notes": list(notes or ()),
    }


def _scale_frames(
    frames: list[np.ndarray], params: dict[str, Any], container: str
) -> tuple[list[np.ndarray], int, int, str, dict[str, Any]]:
    from middleware.src.services.media.gif_upscale.auto import is_auto

    if is_auto(params):
        params = _auto_params(frames, params, container, stream=False)
    algorithm_id = str(params.get("algorithm") or "lanczos").strip().lower()
    registered = get_algorithm(algorithm_id)
    if container not in registered.spec.containers:
        raise AlgorithmError(f"{algorithm_id} does not resample {container} images.")
    available, reason = registered.spec.available()
    if not available:
        raise AlgorithmError(reason or f"{algorithm_id} is unavailable.")
    source_height, source_width = frames[0].shape[:2]
    width, height = _target_size((source_width, source_height), params)
    refusal = _scale_refusal(registered.spec, source_width, source_height, width, height)
    if refusal:
        raise AlgorithmError(refusal)
    scale = width / source_width
    progress = params.get("progress")
    workers = _workers(params)
    # No callback and one worker keep the one batch call. A callback has to run between
    # frames and a frame pool needs single frames, so those jobs scale one frame at a time.
    # A temporal backend needs every frame in one call; a GPU backend would reload its
    # weights for each frame.
    spec = registered.spec
    if (progress is None and workers <= 1) or spec.temporal or spec.needs_gpu:
        opts = {"size": (width, height), "params": params}
        _report(progress, "scale", 0, len(frames))
        scaled = registered.upscale(frames, float(scale), opts)
        _report(progress, "scale", len(frames), len(frames))
    else:
        backend_params = {key: value for key, value in params.items() if key != "progress"}
        opts = {"size": (width, height), "params": backend_params}
        scaled = _scale_frame_by_frame(registered, frames, float(scale), opts, progress, algorithm_id, workers)
    if len(scaled) != len(frames):
        raise AlgorithmError(f"{algorithm_id} returned {len(scaled)} frames for {len(frames)} inputs.")
    return scaled, width, height, algorithm_id, opts


def _scale_frame_by_frame(
    registered: Any,
    frames: list[np.ndarray],
    scale: float,
    opts: dict[str, Any],
    progress: Any,
    algorithm_id: str,
    workers: int = 1,
) -> list[np.ndarray]:
    total = len(frames)
    scaled: list[np.ndarray] = []
    _report(progress, "scale", 0, total)

    def job(frame: np.ndarray) -> np.ndarray:
        return _one_frame(registered, frame, scale, opts, algorithm_id)

    with contextlib.closing(ordered_map(job, frames, workers)) as results:
        for index, one in enumerate(results):
            scaled.append(one)
            _report(progress, "scale", index + 1, total)
    return scaled


def _save_still(frame: np.ndarray, path: str) -> None:
    from PIL import Image

    pixels = np.clip(np.rint(np.asarray(frame) * 255.0), 0, 255).astype(np.uint8)
    image = Image.fromarray(pixels, "RGBA")
    converted = image
    try:
        if Path(path).suffix.lower() in {".jpg", ".jpeg", ".bmp"}:
            converted = image.convert("RGB")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        converted.save(path)
    finally:
        if converted is not image:
            converted.close()
        image.close()


def _target_size(size: tuple[int, int], params: dict[str, Any]) -> tuple[int, int]:
    width, height = size
    if str(params.get("mode") or "factor") == "dimensions":
        width = int(params.get("width") or 0)
        height = int(params.get("height") or 0)
    else:
        factor = float(params.get("factor") or 1)
        width = max(1, round(width * factor))
        height = max(1, round(height * factor))
    if width < 1 or height < 1:
        raise ValueError("target size must be positive")
    return width, height


def _scale_refusal(spec: Any, source_width: int, source_height: int, width: int, height: int) -> str:
    if (width < source_width or height < source_height) and not spec.supports_downscale:
        return f"{spec.id} does not downscale."
    if not spec.supports_scale:
        return ""
    scale_x = width / source_width
    scale_y = height / source_height
    if any(abs(scale_x - allowed) < 1e-3 and abs(scale_y - allowed) < 1e-3 for allowed in spec.supports_scale):
        return ""
    supported = ", ".join(str(value) for value in sorted(spec.supports_scale))
    return f"{spec.id} supports scales {supported}, not {width}x{height} from {source_width}x{source_height}."
