"""Pinned weight files for the GIF upscale backends (#1127, #1133).

Every entry is fetched through ``policy.ensure_weight``, which checks the SHA-256.
Hashes were computed once from the upstream release assets (Anime4K: the v4.0.1
tag's GLSL files); the Hugging Face mirror of anime-6B has the same bytes. A backend without an entry here has no
download path and stays greyed out until its file is cached by hand.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path

from middleware.src.services.media.gif_upscale.policy import (
    Fetch,
    Progress,
    WeightUnavailable,
    cache_dir,
    ensure_weight,
    sha256_file,
    weights_policy,
)

logger = logging.getLogger(__name__)

_RELEASES = "https://github.com/xinntao/Real-ESRGAN/releases/download"
# Anime4K v4.0.1 tag. The GLSL shaders are the weights: neural/anime4k_cnn.py parses them.
_ANIME4K = "https://raw.githubusercontent.com/bloc97/Anime4K/4029bf701ecaa15f163cdc49cffe5501c1acf410/glsl"


@dataclass(frozen=True)
class WeightFile:
    filename: str
    url: str
    sha256: str
    size: int


WEIGHTS: dict[str, WeightFile] = {
    entry.filename: entry
    for entry in (
        WeightFile(
            "RealESRGAN_x4plus.pth",
            f"{_RELEASES}/v0.1.0/RealESRGAN_x4plus.pth",
            "4fa0d38905f75ac06eb49a7951b426670021be3018265fd191d2125df9d682f1",
            67040989,
        ),
        WeightFile(
            "RealESRGAN_x2plus.pth",
            f"{_RELEASES}/v0.2.1/RealESRGAN_x2plus.pth",
            "49fafd45f8fd7aa8d31ab2a22d14d91b536c34494a5cfe31eb5d89c2fa266abb",
            67061725,
        ),
        WeightFile(
            "RealESRGAN_x4plus_anime_6B.pth",
            f"{_RELEASES}/v0.2.2.4/RealESRGAN_x4plus_anime_6B.pth",
            "f872d837d3c90ed2e05227bed711af5671a6fd1c9f7d7e91c911a61f155e99da",
            17938799,
        ),
        WeightFile(
            "realesr-general-x4v3.pth",
            f"{_RELEASES}/v0.2.5.0/realesr-general-x4v3.pth",
            "8dc7edb9ac80ccdc30c3a5dca6616509367f05fbc184ad95b731f05bece96292",
            4885111,
        ),
        WeightFile(
            "realesr-animevideov3.pth",
            f"{_RELEASES}/v0.2.5.0/realesr-animevideov3.pth",
            "b8a8376811077954d82ca3fcf476f1ac3da3e8a68a4f4d71363008000a18b75d",
            2504012,
        ),
        WeightFile(
            "Anime4K_Restore_CNN_S.glsl",
            f"{_ANIME4K}/Restore/Anime4K_Restore_CNN_S.glsl",
            "97c24dc370ab300c108bfaa09db7f175aeff343674842c299cf3940a3d330427",
            17136,
        ),
        WeightFile(
            "Anime4K_Restore_CNN_M.glsl",
            f"{_ANIME4K}/Restore/Anime4K_Restore_CNN_M.glsl",
            "67ea3ed26539e8de3b7d307688535d2ff17e8d147e11dda0247da7770dbecf41",
            35916,
        ),
        WeightFile(
            "Anime4K_Restore_CNN_L.glsl",
            f"{_ANIME4K}/Restore/Anime4K_Restore_CNN_L.glsl",
            "d6efe215e6ee8af1ec560478a91afc1df83fac4ba43b2c806ee61ca2267ed674",
            69921,
        ),
        WeightFile(
            "Anime4K_Restore_CNN_Soft_M.glsl",
            f"{_ANIME4K}/Restore/Anime4K_Restore_CNN_Soft_M.glsl",
            "a78a2c76898e08e09e442a9628c64208c26e8e15789649b8755223f009794c02",
            36016,
        ),
        WeightFile(
            "Anime4K_Restore_CNN_Soft_L.glsl",
            f"{_ANIME4K}/Restore/Anime4K_Restore_CNN_Soft_L.glsl",
            "8f2a5c73b526c6e4c67bce0366f7dcd7410bfa4a31e718240d86f53660788e63",
            70020,
        ),
        WeightFile(
            "Anime4K_Upscale_CNN_x2_S.glsl",
            f"{_ANIME4K}/Upscale/Anime4K_Upscale_CNN_x2_S.glsl",
            "4c53ec2e287908f7ee7bcb266b0170421626d663576468b7d7dafc62962649a4",
            18638,
        ),
        WeightFile(
            "Anime4K_Upscale_CNN_x2_M.glsl",
            f"{_ANIME4K}/Upscale/Anime4K_Upscale_CNN_x2_M.glsl",
            "716e02098a68f0d648761f2b96b4dd139e1cb09b174bb369fca3aa34328fff7e",
            37685,
        ),
        WeightFile(
            "Anime4K_Upscale_CNN_x2_L.glsl",
            f"{_ANIME4K}/Upscale/Anime4K_Upscale_CNN_x2_L.glsl",
            "db1fedf7be82f6fd9034e6bf39b64daf2b7576988bb584ec38f24f5236b1cd97",
            73443,
        ),
    )
}

# (path, size, mtime_ns) -> sha256, so probing the Hugging Face cache hashes a file once.
_HASHES: dict[tuple[str, int, int], str] = {}
_PREFETCH_LOCK = threading.Lock()
_prefetch_thread: threading.Thread | None = None


def sha_for(filename: str) -> str | None:
    entry = WEIGHTS.get(filename)
    return entry.sha256 if entry is not None else None


def hub_root() -> Path:
    return Path.home() / ".cache" / "huggingface" / "hub"


def is_cached(filename: str) -> bool:
    """Cheap presence check for ``available()``. The hash is checked at load time."""
    if (cache_dir() / filename).is_file():
        return True
    root = hub_root()
    return root.is_dir() and any(root.glob(f"**/{filename}"))


def resolve(
    filename: str,
    policy: str | None = None,
    *,
    fetch: Fetch | None = None,
    progress: Progress | None = None,
) -> Path:
    """A verified local copy of ``filename``, downloading it when the policy allows.

    A Hugging Face hub copy is used read-only and only when its hash matches: it is
    never handed to ``ensure_weight``, which deletes a mismatched file.
    """
    policy = weights_policy() if policy is None else policy
    entry = WEIGHTS.get(filename)
    if entry is None:
        raise WeightUnavailable(f"Weight {filename} has no pinned download.")
    cached = cache_dir() / filename
    if not cached.is_file():
        hub_copy = _verified_hub_copy(entry)
        if hub_copy is not None:
            return hub_copy
    return ensure_weight(filename, entry.sha256, entry.url, policy, fetch=fetch, progress=progress)


def job_progress(opts: dict | None, frame_count: int) -> Progress | None:
    """Adapt the pipeline's ``progress(stage, done, total)`` so a download can be cancelled.

    Reported as the start of the scale stage: the Sampler has no download stage, and
    a byte count there would move its bar backwards afterwards.
    """
    callback = ((opts or {}).get("params") or {}).get("progress")
    if not callable(callback):
        return None
    return lambda _done, _total: callback("scale", 0, frame_count)


def prefetch_weights(fetch: Fetch | None = None, policy: str | None = None) -> dict[str, str]:
    """Fetch every pinned file under ``prefetch_all``. Returns filename -> error for failures."""
    policy = weights_policy() if policy is None else policy
    if policy != "prefetch_all":
        return {}
    failures: dict[str, str] = {}
    for filename in WEIGHTS:
        try:
            resolve(filename, policy, fetch=fetch)
        except Exception as exc:  # one bad file must not stop the rest
            failures[filename] = str(exc)
            logger.warning("GIF upscale prefetch of %s failed: %s", filename, exc)
    return failures


def start_prefetch(fetch: Fetch | None = None) -> threading.Thread | None:
    """Start ``prefetch_weights`` on a daemon thread, once per process, under ``prefetch_all``."""
    global _prefetch_thread
    try:
        policy = weights_policy()
    except Exception as exc:
        logger.warning("GIF upscale prefetch skipped: %s", exc)
        return None
    if policy != "prefetch_all":
        return None
    with _PREFETCH_LOCK:
        if _prefetch_thread is not None:
            return None
        _prefetch_thread = threading.Thread(
            target=_prefetch_quietly, args=(fetch, policy), name="gif-upscale-prefetch", daemon=True
        )
        _prefetch_thread.start()
        return _prefetch_thread


def _prefetch_quietly(fetch: Fetch | None, policy: str) -> None:
    try:
        prefetch_weights(fetch, policy)
    except Exception:
        logger.exception("GIF upscale prefetch failed")


def _verified_hub_copy(entry: WeightFile) -> Path | None:
    root = hub_root()
    if not root.is_dir():
        return None
    for candidate in sorted(root.glob(f"**/{entry.filename}")):
        try:
            stat = candidate.stat()
            key = (str(candidate.resolve()), stat.st_size, stat.st_mtime_ns)
            digest = _HASHES.get(key)
            if digest is None:
                digest = _HASHES[key] = sha256_file(candidate)
        except OSError:
            continue
        if digest == entry.sha256:
            return candidate
    return None
