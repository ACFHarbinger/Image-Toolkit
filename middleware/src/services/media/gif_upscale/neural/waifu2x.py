"""waifu2x UpConv7 and CUNet (UpCUNet) 2x, art models, noise level 0-3 or none (#1135).

The networks are literal ports of nagadomi/nunif ``waifu2x/models/upconv_7.py`` and
``cunet.py`` (UpCUNet as converted with ``no_clip=True``). Weights are the JSON
exports in nagadomi/waifu2x ``models/``, pinned in ``weights.py``; their layers
map onto this module's convolutions in definition order, as nunif's
``load_state_from_waifu2x_json`` does. ``opts["params"]["denoise"]`` picks the
noise level: None or -1 is scale only.
"""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from middleware.src.services.media.gif_upscale.base import AlgorithmError, AlgorithmSpec
from middleware.src.services.media.gif_upscale.neural.realesrgan import _nearest_alpha
from middleware.src.services.media.gif_upscale.policy import WeightUnavailable, weights_policy
from middleware.src.services.media.gif_upscale.registry import register_algorithm
from middleware.src.services.media.gif_upscale.tiling import process_tiled
from middleware.src.services.media.gif_upscale.weights import WEIGHTS, is_cached, job_progress, resolve, sha_for

NOISE_LEVELS = (0, 1, 2, 3)
_STATE_CACHE_SIZE = 2


class UpConv7(nn.Module):
    """Six valid 3x3 convs then a 4x4 stride-2 deconv: output is 2x the input minus 14 per side."""

    offset = 14
    multiple = 1

    def __init__(self, in_channels: int = 3, out_channels: int = 3):
        super().__init__()
        widths = (in_channels, 16, 32, 64, 128, 128, 256)
        layers: list[nn.Module] = []
        for cin, cout in zip(widths, widths[1:], strict=False):
            layers += [nn.Conv2d(cin, cout, 3, 1, 0), nn.LeakyReLU(0.1, inplace=True)]
        layers.append(nn.ConvTranspose2d(256, out_channels, 4, 2, 3))
        self.net = nn.Sequential(*layers)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return torch.clamp(self.net(x), 0.0, 1.0)


class SEBlock(nn.Module):
    def __init__(self, channels: int, reduction: int = 8):
        super().__init__()
        self.conv1 = nn.Conv2d(channels, channels // reduction, 1, 1, 0)
        self.conv2 = nn.Conv2d(channels // reduction, channels, 1, 1, 0)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        z = F.adaptive_avg_pool2d(x, 1)
        z = torch.sigmoid(self.conv2(F.relu(self.conv1(z))))
        return x * z


class UNetConv(nn.Module):
    def __init__(self, in_channels: int, mid_channels: int, out_channels: int, se: bool):
        super().__init__()
        self.conv = nn.Sequential(
            nn.Conv2d(in_channels, mid_channels, 3, 1, 0),
            nn.LeakyReLU(0.1, inplace=True),
            nn.Conv2d(mid_channels, out_channels, 3, 1, 0),
            nn.LeakyReLU(0.1, inplace=True),
        )
        self.seblock = SEBlock(out_channels) if se else None

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        z = self.conv(x)
        return self.seblock(z) if self.seblock is not None else z


class UNet1(nn.Module):
    def __init__(self, in_channels: int, out_channels: int):
        super().__init__()
        self.conv1 = UNetConv(in_channels, 32, 64, se=False)
        self.conv1_down = nn.Conv2d(64, 64, 2, 2, 0)
        self.conv2 = UNetConv(64, 128, 64, se=True)
        self.conv2_up = nn.ConvTranspose2d(64, 64, 2, 2, 0)
        self.conv3 = nn.Conv2d(64, 64, 3, 1, 0)
        self.conv_bottom = nn.ConvTranspose2d(64, out_channels, 4, 2, 3)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x1 = self.conv1(x)
        x2 = F.leaky_relu(self.conv1_down(x1), 0.1)
        x2 = F.leaky_relu(self.conv2_up(self.conv2(x2)), 0.1)
        x3 = F.leaky_relu(self.conv3(x1[:, :, 4:-4, 4:-4] + x2), 0.1)
        return self.conv_bottom(x3)


class UNet2(nn.Module):
    def __init__(self, in_channels: int, out_channels: int):
        super().__init__()
        self.conv1 = UNetConv(in_channels, 32, 64, se=False)
        self.conv1_down = nn.Conv2d(64, 64, 2, 2, 0)
        self.conv2 = UNetConv(64, 64, 128, se=True)
        self.conv2_down = nn.Conv2d(128, 128, 2, 2, 0)
        self.conv3 = UNetConv(128, 256, 128, se=True)
        self.conv3_up = nn.ConvTranspose2d(128, 128, 2, 2, 0)
        self.conv4 = UNetConv(128, 64, 64, se=True)
        self.conv4_up = nn.ConvTranspose2d(64, 64, 2, 2, 0)
        self.conv5 = nn.Conv2d(64, 64, 3, 1, 0)
        self.conv_bottom = nn.Conv2d(64, out_channels, 3, 1, 0)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x1 = self.conv1(x)
        x2 = self.conv2(F.leaky_relu(self.conv1_down(x1), 0.1))
        x3 = self.conv3(F.leaky_relu(self.conv2_down(x2), 0.1))
        x3 = F.leaky_relu(self.conv3_up(x3), 0.1)
        x4 = self.conv4(x2[:, :, 4:-4, 4:-4] + x3)
        x4 = F.leaky_relu(self.conv4_up(x4), 0.1)
        x5 = F.leaky_relu(self.conv5(x1[:, :, 16:-16, 16:-16] + x4), 0.1)
        return self.conv_bottom(x5)


class UpCUNet(nn.Module):
    """Two cascaded U-Nets. Output is 2x the input minus 36 per side; the input must be a multiple of 4."""

    offset = 36
    multiple = 4

    def __init__(self, in_channels: int = 3, out_channels: int = 3):
        super().__init__()
        self.unet1 = UNet1(in_channels, out_channels)
        self.unet2 = UNet2(in_channels, out_channels)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        z1 = self.unet1(x)
        z = self.unet2(z1) + z1[:, :, 20:-20, 20:-20]
        return torch.clamp(z, 0.0, 1.0)


def forward_2x(model: nn.Module, tensor: torch.Tensor) -> torch.Tensor:
    """Any 1xCxHxW to 1xCx2Hx2W: replicate-pad by the model's offset (as nunif's renderer does)
    and up to its size multiple, then crop."""
    _, _, height, width = tensor.shape
    pad = model.offset // 2
    multiple = model.multiple
    extra_h = -(height + 2 * pad) % multiple
    extra_w = -(width + 2 * pad) % multiple
    padded = F.pad(tensor, (pad, pad + extra_w, pad, pad + extra_h), mode="replicate")
    return model(padded)[:, :, : height * 2, : width * 2]


@dataclass(frozen=True)
class _Model:
    algorithm_id: str
    arch: str
    detail: str
    vram_mb: int
    tile: int
    # Tiles drop overlap // 4 source pixels per seam; that must cover the receptive radius (offset / 2).
    overlap: int

    def filename(self, denoise: int | None) -> str:
        level = "" if denoise is None else f"noise{denoise}_"
        return f"waifu2x_{self.arch}_art_{level}scale2.0x_model.json"

    def build(self) -> nn.Module:
        return UpConv7() if self.arch == "upconv_7" else UpCUNet()


def _denoise(opts: dict) -> int | None:
    params = (opts or {}).get("params")
    raw = params.get("denoise") if isinstance(params, dict) else None
    if raw is None or raw == "" or raw == -1 or raw == "-1":
        return None
    if isinstance(raw, bool):
        raise AlgorithmError(f"waifu2x denoise must be -1 or 0-3, got {raw!r}.")
    try:
        level = int(raw)
    except (TypeError, ValueError) as exc:
        raise AlgorithmError(f"waifu2x denoise must be -1 or 0-3, got {raw!r}.") from exc
    if level == -1:
        return None
    if level not in NOISE_LEVELS or level != float(raw):
        raise AlgorithmError(f"waifu2x denoise must be -1 or 0-3, got {raw!r}.")
    return level


def _availability(spec: _Model, denoise: int | None = None) -> tuple[bool, str]:
    try:
        policy = weights_policy()
    except ValueError as exc:
        return False, str(exc)
    filename = spec.filename(denoise)
    if is_cached(filename):
        return True, ""
    if policy == "offline":
        return False, (
            f"{spec.algorithm_id} weights are not cached ({filename}, {spec.detail}) "
            "and gif_upscale.weights_policy is offline."
        )
    entry = WEIGHTS.get(filename)
    if entry is None:
        return False, f"{spec.algorithm_id} weights are not cached ({filename}) and have no pinned download."
    return True, f"{filename} ({entry.size / 1e6:.0f} MB) downloads on first use."


_STATES: OrderedDict[tuple[str, int, int], dict[str, torch.Tensor]] = OrderedDict()
_STATES_LOCK = threading.Lock()


def load_json_state(model: nn.Module, path: Path) -> dict[str, torch.Tensor]:
    """A state dict for ``model`` from a waifu2x JSON export, checked layer by layer."""
    stat = path.stat()
    key = (str(path.resolve()), stat.st_size, stat.st_mtime_ns)
    with _STATES_LOCK:
        if key in _STATES:
            _STATES.move_to_end(key)
            return _STATES[key]
    try:
        with path.open("r", encoding="utf-8") as handle:
            layers = json.load(handle)
    except (OSError, ValueError) as exc:
        raise AlgorithmError(f"waifu2x could not read {path.name}: {exc}") from exc
    state = _map_layers(model, layers, path.name)
    with _STATES_LOCK:
        _STATES[key] = state
        while len(_STATES) > _STATE_CACHE_SIZE:
            _STATES.popitem(last=False)
    return state


def _map_layers(model: nn.Module, layers: object, name: str) -> dict[str, torch.Tensor]:
    convs = [(prefix, m) for prefix, m in model.named_modules() if isinstance(m, (nn.Conv2d, nn.ConvTranspose2d))]
    if not isinstance(layers, list) or len(layers) != len(convs):
        count = len(layers) if isinstance(layers, list) else "no"
        raise AlgorithmError(f"waifu2x {name} has {count} layers; the network has {len(convs)}.")
    state: dict[str, torch.Tensor] = {}
    for index, ((prefix, module), layer) in enumerate(zip(convs, layers, strict=True)):
        expected = "nn.SpatialFullConvolution" if isinstance(module, nn.ConvTranspose2d) else "nn.SpatialConvolutionMM"
        kind = layer.get("class_name") if isinstance(layer, dict) else None
        if kind != expected:
            raise AlgorithmError(f"waifu2x {name} layer {index} is {kind}, expected {expected}.")
        if (layer.get("dW"), layer.get("padW")) != (module.stride[1], module.padding[1]):
            raise AlgorithmError(f"waifu2x {name} layer {index} stride/padding does not match the network.")
        for field in ("weight", "bias"):
            target = getattr(module, field)
            try:
                tensor = torch.tensor(np.asarray(layer[field], dtype=np.float32))
            except (KeyError, TypeError, ValueError) as exc:
                raise AlgorithmError(f"waifu2x {name} layer {index} has no usable {field}.") from exc
            if tuple(tensor.shape) != tuple(target.shape):
                raise AlgorithmError(
                    f"waifu2x {name} layer {index} {field} is {tuple(tensor.shape)}, "
                    f"the network wants {tuple(target.shape)}."
                )
            state[f"{prefix}.{field}"] = tensor
    return state


def _check_scale(spec: _Model, scale: float) -> None:
    try:
        factor = float(scale)
    except (TypeError, ValueError) as exc:
        raise AlgorithmError(f"{spec.algorithm_id} supports scale 2.0, not {scale!r}.") from exc
    if factor != factor or abs(factor - 2.0) > 1e-3:
        raise AlgorithmError(f"{spec.algorithm_id} supports scale 2.0, not {scale}.")


def _infer(model: nn.Module, frames: list[np.ndarray], spec: _Model) -> list[np.ndarray]:
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model.eval()
    model.to(device)

    def run(tile: np.ndarray) -> np.ndarray:
        tensor = torch.from_numpy(np.ascontiguousarray(tile.transpose(2, 0, 1))).unsqueeze(0).to(device)
        return forward_2x(model, tensor).squeeze(0).float().cpu().numpy().transpose(1, 2, 0)

    output: list[np.ndarray] = []
    try:
        with torch.no_grad():
            for frame in frames:
                array = np.asarray(frame)
                if array.ndim != 3 or array.shape[2] != 4 or 0 in array.shape[:2]:
                    raise AlgorithmError(f"{spec.algorithm_id} expected HxWx4 frames, got {array.shape}")
                rgb = np.asarray(array[:, :, :3], dtype=np.float32)
                color = process_tiled(rgb, run, scale=2, tile=spec.tile, overlap=spec.overlap)
                color = np.clip(color, 0.0, 1.0).astype(np.float32, copy=False)
                alpha = _nearest_alpha(array[:, :, 3], color.shape[0], color.shape[1])
                output.append(np.dstack([color, alpha]).astype(np.float32, copy=False))
    finally:
        model.to("cpu")
    return output


def _upscale(spec: _Model, frames: list[np.ndarray], scale: float, opts: dict) -> list[np.ndarray]:
    denoise = _denoise(opts)
    ok, reason = _availability(spec, denoise)
    if not ok:
        raise AlgorithmError(reason)
    _check_scale(spec, scale)
    if not frames:
        return []
    filename = spec.filename(denoise)
    try:
        path = resolve(filename, progress=job_progress(opts, len(frames)))
    except WeightUnavailable as exc:
        raise AlgorithmError(f"{spec.algorithm_id}: {exc}") from exc
    from middleware.src.comfy_matrix import gpu_lease, try_admit

    owner = f"gif-upscale-{spec.algorithm_id}"
    refusal = try_admit(owner, estimated_gb=spec.vram_mb / 1024, kind="generate")
    if refusal:
        raise AlgorithmError(refusal)
    try:
        model = spec.build()
        model.load_state_dict(load_json_state(model, path), strict=True)
        return _infer(model, frames, spec)
    finally:
        gpu_lease.release(owner)


def _bind(spec: _Model) -> None:
    def available() -> tuple[bool, str]:
        return _availability(spec)

    def upscale(frames: list[np.ndarray], scale: float, opts: dict) -> list[np.ndarray]:
        return _upscale(spec, frames, scale, opts)

    register_algorithm(
        AlgorithmSpec(
            id=spec.algorithm_id,
            family="waifu2x",
            content="anime",
            kind="neural",
            supports_scale=frozenset({2.0}),
            supports_downscale=False,
            needs_gpu=True,
            vram_mb_estimate=spec.vram_mb,
            license="MIT",
            weights_sha256=sha_for(spec.filename(None)),
            available=available,
        ),
        upscale,
    )


MODELS = (
    _Model("waifu2x-upconv7-2x", "upconv_7", "UpConv7", vram_mb=600, tile=256, overlap=32),
    # SE blocks pool over the whole tile, so tiled output is close to, never equal to, untiled.
    _Model("waifu2x-cunet-2x", "cunet", "CUNet", vram_mb=1500, tile=320, overlap=80),
)

for _model in MODELS:
    _bind(_model)
