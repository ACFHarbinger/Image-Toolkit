"""APISR anime generators: RRDB 2x/4x and GRL 4x (#1137).

The RRDB checkpoints are Real-ESRGAN's RRDBNet with 6 blocks, so they reuse the
in-repo ports. GRL runs spandrel's GRL class, built with the kwargs of APISR's
``test_code/test_utils.load_grl``. Both were checked against APISR's own modules
on the official files: identical output. Weights come from the pinned table in
``weights.py``. The 4x DAT checkpoint is not wired.
"""

from __future__ import annotations

import importlib.util
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import torch
from torch import nn

from middleware.src.models.wrappers.esrgan_wrapper import RRDBNet
from middleware.src.services.media.gif_upscale.base import AlgorithmError, AlgorithmSpec
from middleware.src.services.media.gif_upscale.licenses import LICENSES
from middleware.src.services.media.gif_upscale.neural.realesrgan import _nearest_alpha
from middleware.src.services.media.gif_upscale.neural.realesrgan_photo import (
    RRDBNetX2,
    _check_scale,
    _forward_tiled,
    _prepare,
)
from middleware.src.services.media.gif_upscale.policy import WeightUnavailable, weights_policy
from middleware.src.services.media.gif_upscale.registry import register_algorithm
from middleware.src.services.media.gif_upscale.weights import WEIGHTS, is_cached, job_progress, resolve, sha_for

# APISR's load_grl. Do not take GRLArch().load(): it forces stripe_shift=True,
# which strict-loads the APISR file but computes a different image.
GRL_KWARGS = {
    "upscale": 4,
    "img_size": 64,
    "window_size": 8,
    "depths": [4, 4, 4, 4],
    "embed_dim": 64,
    "num_heads_window": [2, 2, 2, 2],
    "num_heads_stripe": [2, 2, 2, 2],
    "mlp_ratio": 2,
    "qkv_proj_type": "linear",
    "anchor_proj_type": "avgpool",
    "anchor_window_down_factor": 2,
    "out_proj_type": "linear",
    "conv_type": "1conv",
    "upsampler": "nearest+conv",
    "stripe_shift": False,
}
# Attention tables and masks saved by APISR's GRL; spandrel rebuilds them per input size.
_GRL_BUFFERS = ("table_", "index_", "mask_")
_PREFIXES = ("_orig_mod.", "module.")


@dataclass(frozen=True)
class _Apisr:
    algorithm_id: str
    filename: str
    scale: int
    vram_mb: int
    detail: str
    load: Callable[[dict, _Apisr], nn.Module]
    tile: int
    pad: int


def grl_class() -> type[nn.Module]:
    """spandrel's GRL. ``__arch`` is private, so a spandrel upgrade can move it."""
    try:
        from spandrel.architectures.GRL.__arch.grl import GRL
    except Exception as exc:
        raise ImportError(f"spandrel's GRL architecture is not importable: {exc}") from exc
    return GRL


def unwrap_state(blob: object, spec: _Apisr) -> dict:
    """APISR saves ``model_state_dict``; torch.compile and DataParallel add key prefixes."""
    if isinstance(blob, dict):
        for key in ("model_state_dict", "params_ema", "params"):
            if isinstance(blob.get(key), dict):
                blob = blob[key]
                break
    if not isinstance(blob, dict) or not blob:
        raise AlgorithmError(f"{spec.algorithm_id} weights in {spec.filename} are not a state dict.")
    state = {}
    for key, value in blob.items():
        for prefix in _PREFIXES:
            if key.startswith(prefix):
                key = key[len(prefix) :]
        state[key] = value
    return state


def load_rrdb(state: dict, spec: _Apisr) -> nn.Module:
    """Read width, growth and block count from the keys; conv_first's inputs give the scale."""
    try:
        first = state["conv_first.weight"]
        grow = state["body.0.rdb1.conv1.weight"].shape[0]
    except KeyError as exc:
        raise AlgorithmError(f"{spec.algorithm_id} weights in {spec.filename} are not an RRDBNet: no {exc}.") from exc
    blocks = 1 + max(int(key.split(".")[1]) for key in state if key.startswith("body.") and key.split(".")[1].isdigit())
    feat, in_ch = int(first.shape[0]), int(first.shape[1])
    expected_in = {2: 12, 4: 3}[spec.scale]
    if in_ch != expected_in:
        raise AlgorithmError(
            f"{spec.algorithm_id} expects a {spec.scale}x RRDBNet ({expected_in} input channels), "
            f"but {spec.filename} has {in_ch}."
        )
    network = RRDBNetX2 if spec.scale == 2 else RRDBNet
    model = network(num_feat=feat, num_block=blocks, num_grow_ch=int(grow))
    _strict_load(model, state, spec)
    return model


def load_grl(state: dict, spec: _Apisr) -> nn.Module:
    try:
        model = grl_class()(**GRL_KWARGS)
    except ImportError as exc:
        raise AlgorithmError(f"{spec.algorithm_id}: {exc}") from exc
    _strict_load(model, {k: v for k, v in state.items() if not k.startswith(_GRL_BUFFERS)}, spec)
    return model


def _strict_load(model: nn.Module, state: dict, spec: _Apisr) -> None:
    try:
        model.load_state_dict(state, strict=True)
    except (RuntimeError, ValueError) as exc:
        raise AlgorithmError(f"{spec.algorithm_id} weights in {spec.filename} do not match the network: {exc}") from exc


def spandrel_installed() -> bool:
    # Importing spandrel pulls in torchvision and torch._dynamo (seconds, ~25 s cold), and
    # list_algorithms runs on the GUI thread, so only probe for the package here.
    return importlib.util.find_spec("spandrel") is not None


def _availability(spec: _Apisr) -> tuple[bool, str]:
    if spec.load is load_grl and not spandrel_installed():
        return False, f"{spec.algorithm_id} needs spandrel, which is not installed."
    try:
        policy = weights_policy()
    except ValueError as exc:
        return False, str(exc)
    if is_cached(spec.filename):
        return True, ""
    if policy == "offline":
        return False, (
            f"{spec.algorithm_id} weights are not cached ({spec.filename}, {spec.detail}) "
            "and gif_upscale.weights_policy is offline."
        )
    entry = WEIGHTS.get(spec.filename)
    if entry is None:
        return False, f"{spec.algorithm_id} weights are not cached ({spec.filename}) and have no pinned download."
    return True, f"{spec.filename} ({entry.size / 1e6:.0f} MB) downloads on first use."


def _read(path: Path, spec: _Apisr) -> dict:
    try:
        blob = torch.load(path, map_location="cpu", weights_only=True)
    except Exception as exc:
        raise AlgorithmError(f"{spec.algorithm_id} could not read {spec.filename}: {exc}") from exc
    return unwrap_state(blob, spec)


def infer(model: nn.Module, frames: list[np.ndarray], spec: _Apisr) -> list[np.ndarray]:
    """RGB in 0..1, as APISR's inference feeds it. Alpha is resized nearest."""
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model.eval()
    model.to(device)
    output: list[np.ndarray] = []
    try:
        with torch.no_grad():
            for frame in frames:
                array = _prepare(frame, spec.algorithm_id)
                rgb = np.ascontiguousarray(np.asarray(array[:, :, :3], dtype=np.float32).transpose(2, 0, 1))
                tensor = torch.from_numpy(rgb).unsqueeze(0).to(device)
                pred = _forward_tiled(model, tensor, spec.scale, tile=spec.tile, pad=spec.pad)
                color = np.transpose(pred.squeeze(0).clamp(0, 1).numpy(), (1, 2, 0)).astype(np.float32, copy=False)
                alpha = _nearest_alpha(array[:, :, 3], color.shape[0], color.shape[1])
                output.append(np.dstack([color, alpha]).astype(np.float32, copy=False))
    finally:
        model.to("cpu")
    return output


def upscale(spec: _Apisr, frames: list[np.ndarray], scale: float, opts: dict) -> list[np.ndarray]:
    ok, reason = _availability(spec)
    if not ok:
        raise AlgorithmError(reason)
    _check_scale(spec, scale)
    if not frames:
        return []
    try:
        path = resolve(spec.filename, progress=job_progress(opts, len(frames)))
    except WeightUnavailable as exc:
        raise AlgorithmError(f"{spec.algorithm_id}: {exc}") from exc
    from middleware.src.comfy_matrix import gpu_lease, try_admit

    owner = f"gif-upscale-{spec.algorithm_id}"
    refusal = try_admit(owner, estimated_gb=spec.vram_mb / 1024, kind="generate")
    if refusal:
        raise AlgorithmError(refusal)
    try:
        return infer(spec.load(_read(path, spec), spec), frames, spec)
    finally:
        gpu_lease.release(owner)


def _bind(spec: _Apisr) -> None:
    def available() -> tuple[bool, str]:
        return _availability(spec)

    def run(frames: list[np.ndarray], scale: float, opts: dict) -> list[np.ndarray]:
        return upscale(spec, frames, scale, opts)

    register_algorithm(
        AlgorithmSpec(
            id=spec.algorithm_id,
            family="apisr",
            content="anime",
            kind="neural",
            supports_scale=frozenset({float(spec.scale)}),
            supports_downscale=False,
            needs_gpu=True,
            vram_mb_estimate=spec.vram_mb,
            license=LICENSES["apisr"].spdx,
            weights_sha256=sha_for(spec.filename),
            containers=("gif", "still"),
            available=available,
        ),
        run,
    )


MODELS = (
    _Apisr("apisr-rrdb-2x", "2x_APISR_RRDB_GAN_generator.pth", 2, 1500, "6-block RRDBNet", load_rrdb, 400, 16),
    _Apisr("apisr-rrdb-4x", "4x_APISR_RRDB_GAN_generator.pth", 4, 1500, "6-block RRDBNet", load_rrdb, 400, 16),
    # Attention memory grows with the tile area, so GRL takes smaller tiles.
    _Apisr("apisr-grl-4x", "4x_APISR_GRL_GAN_generator.pth", 4, 3000, "tiny GRL", load_grl, 192, 16),
)

for _model in MODELS:
    _bind(_model)
