"""Reduced-pass GIF palette (#1165). Default off.

A palette taken from unscaled frames, the first K frames, or the file's own
palettes skips the sample-and-scale pass. The dering clamp is not a color hull,
so those palettes can miss colors the scaler introduces; callers measure that
error instead of treating the source samples as a cover of the output.
"""

from __future__ import annotations

import time
from typing import Any

import numpy as np

from middleware.src.services.media.gif_upscale.base import AlgorithmError

MODES = ("off", "unscaled", "first_k", "source")
FIRST_K = 64


def reduced_palette_mode(params: dict[str, Any]) -> str:
    """``off`` keeps the scaled sample pass. Anything else must be one of ``MODES``."""
    mode = str(params.get("reduced_palette") or "off").strip().lower()
    if mode not in MODES:
        names = ", ".join(MODES)
        raise AlgorithmError(f"Unknown reduced_palette {mode!r}; use {names}.")
    return mode


def sample_indexes(count: int, mode: str) -> set[int]:
    """Frames ``unscaled`` and ``first_k`` read. ``unscaled`` uses the scaled pass's stride."""
    if count < 1:
        return set()
    if mode == "unscaled":
        stride = max(1, count // 16)
        return set(range(0, count, stride))
    if mode == "first_k":
        return set(range(min(FIRST_K, count)))
    raise AlgorithmError(f"reduced palette {mode!r} does not sample frames.")


def source_sample(path: str, progress: Any = None) -> np.ndarray:
    """One opaque RGBA row of the GIF's global and local color tables.

    Pillow drops a local table from ``getpalette`` after it merges identical
    frames, so the tables are read from the file. The transparent index of each
    frame is skipped. No table at all is an error: this mode must not quietly
    build a palette from scaled pixels.
    """
    from middleware.src.services.media.gif_upscale.parallel_decode import scan_gif

    try:
        info, frames = scan_gif(path)
    except (OSError, ValueError) as exc:
        raise AlgorithmError(f"reduced_palette 'source' could not read a GIF palette: {exc}") from exc
    colors: list[tuple[int, int, int]] = []
    seen: set[tuple[int, int, int]] = set()
    total = len(frames)
    for index, frame in enumerate(frames):
        if progress is not None:
            progress("decode", index, total)
        _add_table(frame.lct or info.gct, frame.transparent, colors, seen)
    if not colors:
        raise AlgorithmError("reduced_palette 'source' found no GIF palette; refusing to fall back.")
    row = np.array(colors, dtype=np.uint8).reshape(1, len(colors), 3)
    alpha = np.full((1, len(colors), 1), 255, dtype=np.uint8)
    return np.concatenate([row, alpha], axis=2)


def samples_from_frames(frames: list[np.ndarray], mode: str, input_path: str) -> list[np.ndarray]:
    if mode == "source":
        return [source_sample(input_path)]
    wanted = sample_indexes(len(frames), mode)
    return [np.ascontiguousarray(frames[index]) for index in sorted(wanted)]


def quantize_samples(samples: list[np.ndarray], palette_mode: str, *, transparent: bool) -> np.ndarray:
    from middleware.src.services.media.gif_upscale.encode import _shared_palette

    colors = 255 if transparent else 256
    palette = _shared_palette(samples, colors, palette_mode)
    if transparent:
        palette = np.vstack([np.zeros((1, 3), dtype=np.float32), palette])
    return palette


def write_indexed(
    path: str,
    frames: list[np.ndarray],
    durations: list[int],
    loop: int,
    palette: np.ndarray,
    *,
    transparent: bool,
    dither: str,
    quality: str,
    workers: int,
    progress: Any,
    timings: dict[str, float],
) -> None:
    """Index uint8 RGBA ``frames`` with ``palette`` and write one GIF.

    Uses Pillow's saver, the same one as the scaled-palette path, so identical
    frames are kept or merged the same way.
    """
    from pathlib import Path

    from middleware.src.services.media.gif_upscale.encode import _bayer_grid, _paletted, build_palette_lut, index_frame

    started = time.perf_counter()
    active = palette[1:] if transparent else palette
    lut = build_palette_lut(active) if str(quality).strip().lower() != "exact" else None
    _bayer_grid(*frames[0].shape[:2])
    timings["palette"] = timings.get("palette", 0.0) + time.perf_counter() - started
    images = []
    total = len(frames)
    if progress is not None:
        progress("encode", 0, total)
    for index, frame in enumerate(frames):
        started = time.perf_counter()
        indexed = index_frame(frame, palette, transparent=transparent, dither=dither, quality=quality, lut=lut)
        timings["index"] = timings.get("index", 0.0) + time.perf_counter() - started
        images.append(_paletted(indexed, palette))
        if progress is not None and index + 1 < total:
            progress("encode", index + 1, total)
    extra: dict[str, int | bool] = {"disposal": 2, "optimize": False}
    if transparent:
        extra["transparency"] = 0
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    images[0].save(
        path,
        format="GIF",
        save_all=True,
        append_images=images[1:],
        duration=list(durations),
        loop=int(loop),
        **extra,
    )
    timings["lzw"] = timings.get("lzw", 0.0) + time.perf_counter() - started
    for image in images:
        image.close()


def _add_table(
    table: bytes,
    skip: int | None,
    colors: list[tuple[int, int, int]],
    seen: set[tuple[int, int, int]],
) -> None:
    entries = len(table) // 3
    for entry in range(entries):
        if entry == skip:
            continue
        color = (table[entry * 3], table[entry * 3 + 1], table[entry * 3 + 2])
        if color in seen:
            continue
        seen.add(color)
        colors.append(color)
