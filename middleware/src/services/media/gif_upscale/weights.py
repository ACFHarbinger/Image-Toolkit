"""Pinned weight files for the GIF upscale backends (#1127, #1133, #1135).

Every entry is fetched through ``policy.ensure_weight``, which checks the SHA-256.
Hashes were computed once from the upstream release assets; the Hugging Face
mirror of anime-6B has the same bytes. The waifu2x JSON hashes were taken from files
that matched their git blob ids at the pinned commit. A backend without an entry here has no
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
# waifu2x master as of 2023-02-23; raw files at a commit cannot change under the hash.
_WAIFU2X = "https://raw.githubusercontent.com/nagadomi/waifu2x/cc385f97a9debfe611316aabfd5d8bb30ba2dbeb/models"


@dataclass(frozen=True)
class WeightFile:
    filename: str
    url: str
    sha256: str
    size: int


def _waifu2x(arch: str, upstream: str, sha256: str, size: int) -> WeightFile:
    """Upstream names repeat across architectures, so the cache name carries the arch."""
    return WeightFile(f"waifu2x_{arch}_art_{upstream}", f"{_WAIFU2X}/{arch}/art/{upstream}", sha256, size)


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
        _waifu2x(
            "cunet",
            "noise0_scale2.0x_model.json",
            "e19f91b527d4f63b0fec1941eec5cf780643da3c02aeeeed817b0b4ece0e5c55",
            24330771,
        ),
        _waifu2x(
            "cunet",
            "noise1_scale2.0x_model.json",
            "0d7872907b71e6db0a46f93a4414de159ba2aeda77833d6ffc7b51a1995c17f9",
            24329046,
        ),
        _waifu2x(
            "cunet",
            "noise2_scale2.0x_model.json",
            "0ddfaf9be36f888a145958b052bd6aec2ea1e37903250576ff1276a8513b8436",
            24321854,
        ),
        _waifu2x(
            "cunet",
            "noise3_scale2.0x_model.json",
            "491d7a99dc99292d65ccc395e4c1933bf7b0543dee2710b786f9f742aad6a831",
            24309642,
        ),
        _waifu2x(
            "cunet",
            "scale2.0x_model.json",
            "b04dc3718e61a2c4e3ada1584ddafa6938dded73fa1aa8deae4484a11f757ade",
            24511697,
        ),
        _waifu2x(
            "upconv_7",
            "noise0_scale2.0x_model.json",
            "f162822427316af890a4ed87c32d593d7b7802f86a43e48074db136b9e150143",
            10554843,
        ),
        _waifu2x(
            "upconv_7",
            "noise1_scale2.0x_model.json",
            "6c0688159ab0023619d1b0e472fead370619df1d36251f14f299edc43b30d1e3",
            10551050,
        ),
        _waifu2x(
            "upconv_7",
            "noise2_scale2.0x_model.json",
            "52f6c17d7f5c2d5cb0010ee3c24a45deab16837b674f5d39c0358b73362b6f07",
            10548439,
        ),
        _waifu2x(
            "upconv_7",
            "noise3_scale2.0x_model.json",
            "bf3d813527a5d5974b99452a89b8b8a896744bb7a89cffbd0e2eead4eb0d797a",
            10540364,
        ),
        _waifu2x(
            "upconv_7",
            "scale2.0x_model.json",
            "8e5e66b0826607d29c038d5b8399b71fe9cc23950eb5ec57be5ab1f865f1ca31",
            10625676,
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
