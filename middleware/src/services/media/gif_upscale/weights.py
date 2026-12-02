"""Pinned weight files for the GIF upscale backends (#1127, #1133).

Every entry is fetched through ``policy.ensure_weight``, which checks the SHA-256.
Hashes were computed once from the upstream release assets; the Hugging Face
mirror of anime-6B has the same bytes. GitHub publishes no digest for the APISR
assets, so theirs pin the bytes downloaded on 2026-12-02 (#1137). A backend
without an entry here has no download path and stays greyed out until its file
is cached by hand.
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
_APISR = "https://github.com/Kiteretsu77/APISR/releases/download"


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
            "2x_APISR_RRDB_GAN_generator.pth",
            f"{_APISR}/v0.1.0/2x_APISR_RRDB_GAN_generator.pth",
            "3b0d2b3a3c0461ac17d00f4f32240666fb832b738ea5a48449b1acf07fbb07e5",
            17960938,
        ),
        WeightFile(
            "4x_APISR_RRDB_GAN_generator.pth",
            f"{_APISR}/v0.2.0/4x_APISR_RRDB_GAN_generator.pth",
            "6bd14a66224c90d4754011f378ac828b18e221f2d031026ec99cb5facdf40c19",
            17942618,
        ),
        WeightFile(
            "4x_APISR_GRL_GAN_generator.pth",
            f"{_APISR}/v0.1.0/4x_APISR_GRL_GAN_generator.pth",
            "56fff250139563dea59c4ca81af19cc098d94dc3abaad23640f14cec488e5da1",
            6479400,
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
