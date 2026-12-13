"""Pinned weight files for the GIF upscale backends (#1127, #1133).

Every entry is fetched through ``policy.ensure_weight``, which checks the SHA-256.
Hashes were computed once from the upstream release assets; the Hugging Face
mirror of anime-6B has the same bytes. A backend without an entry here has no
download path and stays greyed out until its file is cached by hand. Anime4K pins
the v4.0.1 tag's GLSL files; Real-CUGAN is pinned to a GitHub mirror commit whose
files match the JacksonYan/Real-CUGAN Hugging Face LFS hashes (#1134); the waifu2x
JSON hashes match their git blob ids at the pinned commit.
GitHub publishes no digest for the APISR assets, so theirs pin the bytes
downloaded on 2026-12-02 (#1137).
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

_ANIME4K = "https://raw.githubusercontent.com/bloc97/Anime4K/4029bf701ecaa15f163cdc49cffe5501c1acf410/glsl"
_CUGAN = "https://raw.githubusercontent.com/wuzerun-888/Real-CUGAN/a5814b68a484b140d127ff2d400479a292f27859/weights_v3"
_WAIFU2X = "https://raw.githubusercontent.com/nagadomi/waifu2x/cc385f97a9debfe611316aabfd5d8bb30ba2dbeb/models"
_ANIMESR_MIRROR = "https://huggingface.co/kadirnar/AnimeSR_v2/resolve/63fe75a3cdc43ed13cd483e653d64da8c213dac0"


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
        WeightFile(
            "up2x-latest-conservative.pth",
            f"{_CUGAN}/up2x-latest-conservative.pth",
            "6cfe3b23687915d08ba96010f25198d9cfe8a683aa4131f1acf7eaa58ee1de93",
            5147249,
        ),
        WeightFile(
            "up2x-latest-denoise1x.pth",
            f"{_CUGAN}/up2x-latest-denoise1x.pth",
            "2e783c39da6a6394fbc250fdd069c55eaedc43971c4f2405322f18949ce38573",
            5147249,
        ),
        WeightFile(
            "up2x-latest-denoise2x.pth",
            f"{_CUGAN}/up2x-latest-denoise2x.pth",
            "8188b3faef4258cf748c59360cbc8086ebedf4a63eb9d5d6637d45f819d32496",
            5147249,
        ),
        WeightFile(
            "up2x-latest-denoise3x.pth",
            f"{_CUGAN}/up2x-latest-denoise3x.pth",
            "0a14739f3f5fcbd74ec3ce2806d13a47916c916b20afe4a39d95f6df4ca6abd8",
            5147249,
        ),
        WeightFile(
            "up2x-latest-no-denoise.pth",
            f"{_CUGAN}/up2x-latest-no-denoise.pth",
            "f491f9ecf6964ead9f3a36bf03e83527f32c6a341b683f7378ac6c1e2a5f0d16",
            5147249,
        ),
        WeightFile(
            "up3x-latest-conservative.pth",
            f"{_CUGAN}/up3x-latest-conservative.pth",
            "f6ea5fd20380413beb2701182483fd80c2e86f3b3f08053eb3df4975184aefe3",
            5154161,
        ),
        WeightFile(
            "up3x-latest-denoise3x.pth",
            f"{_CUGAN}/up3x-latest-denoise3x.pth",
            "39f1e6e90d50e5528a63f4ba1866bad23365a737cbea22a80769b2ec4c1c3285",
            5154161,
        ),
        WeightFile(
            "up3x-latest-no-denoise.pth",
            f"{_CUGAN}/up3x-latest-no-denoise.pth",
            "763f0a87e70d744673f1a41db5396d5f334d22de97fff68ffc40deb91404a584",
            5154161,
        ),
        WeightFile(
            "up4x-latest-conservative.pth",
            f"{_CUGAN}/up4x-latest-conservative.pth",
            "a8c8185def699b0883662a02df0ef2e6db3b0275170b6cc0d28089b64b273427",
            5636403,
        ),
        WeightFile(
            "up4x-latest-denoise3x.pth",
            f"{_CUGAN}/up4x-latest-denoise3x.pth",
            "42bd8fcdae37c12c5b25ed59625266bfa65780071a8d38192d83756cb85e98dd",
            5636403,
        ),
        WeightFile(
            "up4x-latest-no-denoise.pth",
            f"{_CUGAN}/up4x-latest-no-denoise.pth",
            "aaf3ef78a488cce5d3842154925eb70ff8423b8298e2cd189ec66eb7f6f66fae",
            5636403,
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
        WeightFile(
            "AnimeSR_v2.pth",
            f"{_ANIMESR_MIRROR}/AnimeSR_v2.pth",
            "d0f29c8966b53718828bd424bbdc306e7ff0cbf6350beadaf8b5b2500b108548",
            5996559,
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
