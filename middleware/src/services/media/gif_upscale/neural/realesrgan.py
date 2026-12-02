"""Real-ESRGAN anime-6B through the existing RRDBNet wrapper.

The file comes from the pinned table in ``weights.py`` and is handed to the wrapper
as a path, so the wrapper never reaches the Hugging Face Hub. The SRVGG ids,
animevideov3 included, register in ``realesrgan_photo``.
"""

from __future__ import annotations

import numpy as np

from middleware.src.services.media.gif_upscale.base import AlgorithmError, AlgorithmSpec
from middleware.src.services.media.gif_upscale.policy import WeightUnavailable, weights_policy
from middleware.src.services.media.gif_upscale.registry import register_algorithm
from middleware.src.services.media.gif_upscale.weights import WEIGHTS, is_cached, job_progress, resolve, sha_for

_ANIME_FILE = "RealESRGAN_x4plus_anime_6B.pth"
_OWNER = "gif-upscale-realesrgan-anime-6b"


def _anime_available() -> tuple[bool, str]:
    try:
        policy = weights_policy()
    except ValueError as exc:
        return False, str(exc)
    if is_cached(_ANIME_FILE):
        return True, ""
    if policy == "offline":
        return False, ("realesrgan-anime-6b weights are not cached and gif_upscale.weights_policy is offline.")
    return True, f"{_ANIME_FILE} ({WEIGHTS[_ANIME_FILE].size / 1e6:.0f} MB) downloads on first use."


def _upscale_anime(frames: list[np.ndarray], scale: float, opts: dict) -> list[np.ndarray]:
    del scale
    ok, reason = _anime_available()
    if not ok:
        raise AlgorithmError(reason)
    from middleware.src.comfy_matrix import gpu_lease, try_admit
    from middleware.src.models.wrappers.esrgan_wrapper import ESRGANWrapper

    try:
        checkpoint = resolve(_ANIME_FILE, progress=job_progress(opts, len(frames)))
    except WeightUnavailable as exc:
        raise AlgorithmError(f"realesrgan-anime-6b: {exc}") from exc
    refusal = try_admit(_OWNER, estimated_gb=1.5, kind="generate")
    if refusal:
        raise AlgorithmError(refusal)
    try:
        wrapper = ESRGANWrapper(
            scale=4,
            num_block=6,
            checkpoint_path=str(checkpoint),
            local_files_only=True,
        )
        output: list[np.ndarray] = []
        for frame in frames:
            rgb = np.clip(np.rint(frame[:, :, :3] * 255.0), 0, 255).astype(np.uint8)
            bgr = wrapper.upscale(rgb[:, :, ::-1])
            color = bgr[:, :, ::-1].astype(np.float32) / 255.0
            alpha = _nearest_alpha(frame[:, :, 3], color.shape[0], color.shape[1])
            output.append(np.dstack([color, alpha]))
        return output
    finally:
        gpu_lease.release(_OWNER)


def _nearest_alpha(alpha: np.ndarray, height: int, width: int) -> np.ndarray:
    from PIL import Image

    image = Image.fromarray(np.clip(np.rint(alpha * 255.0), 0, 255).astype(np.uint8), "L")
    try:
        resized = image.resize((width, height), Image.Resampling.NEAREST)
        try:
            return np.asarray(resized).astype(np.float32) / 255.0
        finally:
            resized.close()
    finally:
        image.close()


register_algorithm(
    AlgorithmSpec(
        id="realesrgan-anime-6b",
        family="realesrgan",
        content="anime",
        kind="neural",
        supports_scale=frozenset({4.0}),
        supports_downscale=False,
        needs_gpu=True,
        vram_mb_estimate=1500,
        license="BSD-3-Clause",
        weights_sha256=sha_for(_ANIME_FILE),
        available=_anime_available,
    ),
    _upscale_anime,
)
