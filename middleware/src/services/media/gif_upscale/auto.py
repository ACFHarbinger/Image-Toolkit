"""Content auto-detection and the default backend table (G4-1, #1143).

``classify`` sorts a clip into pixel, anime or photo with cheap numpy statistics.
``recommend`` walks the table row for (content, direction, GPU) and returns the
first backend that can run this exact job. Every row ends in a CPU backend that
takes any scale, and the reason always names what was picked, so the result is
never a silent Lanczos. The table is a first cut from documented model strengths;
measured tuning waits for the corpus harness (#1126).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from middleware.src.services.media.gif_upscale.base import AlgorithmError
from middleware.src.services.media.gif_upscale.classical.pixel import looks_like_pixel_art
from middleware.src.services.media.gif_upscale.registry import get_algorithm

AUTO_ID = "auto"
CONTENTS = ("pixel", "anime", "photo")

_SAMPLE_FRAMES = 6
# A neighbor step at or below this (0..255) counts as flat; cel shading is flat, photo grain is not.
_FLAT_STEP = 3
# Steps in this band are soft gradients: common in photos, rare between anime cels and lines.
_MID_LOW, _MID_HIGH = 4, 40
_ANIME_FLAT = 0.5
_ANIME_FLAT_WITH_FEW_MIDS = 0.3
_ANIME_MAX_MIDS = 0.25
# Native 1x sprites have no block structure, so looks_like_pixel_art misses them. A small
# palette with hard edges catches them; a dithered photo has few colors but mostly mid steps.
_PIXEL_MAX_COLORS = 32
_PIXEL_MAX_MIDS = 0.25

_DOWN_SMOOTH = ("linear-light", "ssim-downscale", "area")
_PIXEL_UP = ("xbrz", "hqx", "scale3x", "scale2x", "integer-nearest", "nearest")
_PIXEL_DOWN = ("nearest", "area")
_ANIME_UP_CPU = ("anime4k", "lanczos3-dering")
_PHOTO_UP_CPU = ("lanczos3-dering", "ewa-jinc")

# (content, "up" | "down", GPU present) -> algorithm ids, best first.
RECOMMENDATIONS: dict[tuple[str, str, bool], tuple[str, ...]] = {
    ("pixel", "up", True): _PIXEL_UP,
    ("pixel", "up", False): _PIXEL_UP,
    ("pixel", "down", True): _PIXEL_DOWN,
    ("pixel", "down", False): _PIXEL_DOWN,
    ("anime", "up", True): ("realesrgan-animevideov3", "realesrgan-anime-6b", *_ANIME_UP_CPU),
    ("anime", "up", False): _ANIME_UP_CPU,
    ("anime", "down", True): _DOWN_SMOOTH,
    ("anime", "down", False): _DOWN_SMOOTH,
    ("photo", "up", True): ("realesrgan-general-x4v3", "realesrgan-x4plus", "realesrgan-x2plus", *_PHOTO_UP_CPU),
    ("photo", "up", False): _PHOTO_UP_CPU,
    ("photo", "down", True): _DOWN_SMOOTH,
    ("photo", "down", False): _DOWN_SMOOTH,
}

# Tests patch this to make backends unavailable; AlgorithmSpec is frozen.
_lookup = get_algorithm


@dataclass(frozen=True)
class Recommendation:
    algorithm_id: str
    content: str
    reason: str


def is_auto(params: dict[str, Any]) -> bool:
    return str(params.get("algorithm") or "").strip().lower() == AUTO_ID


def _sample(frames: Sequence[np.ndarray]) -> list[np.ndarray]:
    if not frames:
        raise AlgorithmError("auto needs at least one frame to classify.")
    count = len(frames)
    picks = sorted({round(i * (count - 1) / max(1, _SAMPLE_FRAMES - 1)) for i in range(_SAMPLE_FRAMES)})
    return [_uint8(frames[index]) for index in picks]


def _uint8(frame: np.ndarray) -> np.ndarray:
    array = np.asarray(frame)
    if array.dtype != np.uint8:
        array = np.clip(np.rint(array.astype(np.float32) * 255.0), 0, 255).astype(np.uint8)
    if array.ndim == 2:
        array = np.repeat(array[:, :, None], 3, axis=2)
    return array


def content_stats(frame: np.ndarray) -> dict[str, float]:
    """Flat-step and mid-step ratios over neighbor pairs where both pixels are visible, and the visible color count."""
    image = _uint8(frame)
    rgb = image[:, :, :3].astype(np.int16)
    visible = image[:, :, 3] >= 128 if image.shape[2] == 4 else np.ones(image.shape[:2], dtype=bool)
    packed = (image[:, :, 0].astype(np.int32) << 16) | (image[:, :, 1].astype(np.int32) << 8) | image[:, :, 2]
    colors = float(np.unique(packed[visible]).size)
    steps = []
    if rgb.shape[1] > 1:
        step = np.abs(np.diff(rgb, axis=1)).max(axis=2)
        steps.append(step[visible[:, 1:] & visible[:, :-1]])
    if rgb.shape[0] > 1:
        step = np.abs(np.diff(rgb, axis=0)).max(axis=2)
        steps.append(step[visible[1:, :] & visible[:-1, :]])
    flat = np.concatenate(steps) if steps else np.empty(0, dtype=np.int16)
    if flat.size == 0:
        return {"flat": 1.0, "mid": 0.0, "colors": colors}
    return {
        "flat": float(np.mean(flat <= _FLAT_STEP)),
        "mid": float(np.mean((flat >= _MID_LOW) & (flat <= _MID_HIGH))),
        "colors": colors,
    }


def classify(frames: Sequence[np.ndarray]) -> str:
    """'pixel' | 'anime' | 'photo'.

    Pixel is a block-constant majority of the sampled frames (integer-scaled art) or a
    small hard-edged palette (native 1x sprites).
    """
    sampled = _sample(frames)
    if sum(looks_like_pixel_art(frame) for frame in sampled) * 2 >= len(sampled):
        return "pixel"
    stats = [content_stats(frame) for frame in sampled]
    flat = float(np.median([item["flat"] for item in stats]))
    mid = float(np.median([item["mid"] for item in stats]))
    colors = float(np.median([item["colors"] for item in stats]))
    if colors <= _PIXEL_MAX_COLORS and mid <= _PIXEL_MAX_MIDS:
        return "pixel"
    if flat >= _ANIME_FLAT or (flat >= _ANIME_FLAT_WITH_FEW_MIDS and mid <= _ANIME_MAX_MIDS):
        return "anime"
    return "photo"


def _gpu_present(params: dict[str, Any] | None = None) -> bool:
    device = str((params or {}).get("device") or "").strip().lower()
    if device == "cpu":
        return False
    from middleware.src.services.media.gif_upscale.estimate import _default_gpu_probe

    return bool(_default_gpu_probe()[0])


def _skip_reason(
    algorithm_id: str, container: str, source: tuple[int, int], target: tuple[int, int], gpu: bool, stream: bool
) -> str:
    from middleware.src.services.media.gif_upscale.pipeline import _scale_refusal

    try:
        spec = _lookup(algorithm_id).spec
    except AlgorithmError:
        return "not registered"
    if container not in spec.containers:
        return f"no {container}"
    if spec.needs_gpu and not gpu:
        return "needs a GPU"
    if spec.needs_gpu and stream:
        return "long clips stream on CPU"
    if algorithm_id == "integer-nearest" and (target[0] % source[0] or target[1] % source[1]):
        return "integer scales only"
    refusal = _scale_refusal(spec, source[0], source[1], target[0], target[1])
    if refusal:
        return "scale"
    try:
        available, why = spec.available()
    except Exception as exc:  # a broken probe skips the row, like list_algorithms
        available, why = False, str(exc)
    return "" if available else (why or "unavailable")


def recommend(
    frames: Sequence[np.ndarray],
    width: int,
    height: int,
    *,
    container: str = "gif",
    gpu: bool | None = None,
    stream: bool = False,
    params: dict[str, Any] | None = None,
) -> Recommendation:
    """The first table entry that can scale these frames to ``width`` x ``height``.

    Raises AlgorithmError naming every candidate when none can.
    """
    content = classify(frames)
    first = np.asarray(frames[0])
    source = (int(first.shape[1]), int(first.shape[0]))
    target = (int(width), int(height))
    direction = "down" if target[0] < source[0] or target[1] < source[1] else "up"
    has_gpu = _gpu_present(params) if gpu is None else bool(gpu)
    candidates = RECOMMENDATIONS[(content, direction, has_gpu)]
    skipped: list[str] = []
    for algorithm_id in candidates:
        why = _skip_reason(algorithm_id, container, source, target, has_gpu, stream)
        if not why:
            reason = f"{content} {direction}scale on {'gpu' if has_gpu else 'cpu'} -> {algorithm_id}"
            if skipped:
                reason += f" (skipped {'; '.join(skipped)})"
            return Recommendation(algorithm_id, content, reason)
        skipped.append(f"{algorithm_id}: {why}")
    raise AlgorithmError(
        f"auto found no usable backend for {content} {direction}scale "
        f"{source[0]}x{source[1]} -> {target[0]}x{target[1]}. Tried {'; '.join(skipped)}."
    )


def sample_path_frames(path: str, container: str, limit: int = 48) -> list[np.ndarray]:
    """Up to ``limit`` leading RGBA frames. A long clip is judged by its opening, not a full decode."""
    if container == "gif":
        from middleware.src.services.media.gif_upscale.io import iter_gif_frames

        frames: list[np.ndarray] = []
        source = iter_gif_frames(path)
        try:
            for frame, _duration, _loop in source:
                frames.append(frame)
                if len(frames) >= limit:
                    break
        finally:
            source.close()
        return frames
    from PIL import Image

    with Image.open(path) as image:
        return [np.asarray(image.convert("RGBA")).copy()]
