"""Real-CUGAN 2x/3x/4x (bilibili/ailab upcunet_v3, MIT) with its denoise levels (#1134).

Plain-torch port; the parameter names match the official ``up{2,3,4}x-latest-*.pth``
state dicts. One registry id per weight file, because the Sampler only sends an
algorithm id: ``realcugan-<n>x`` is the conservative level, ``realcugan-<n>x-<level>``
the others.

Every SE block gates channels by a mean over the whole feature map, so naive tiles
would each get their own gates and show seams. Large frames instead run one pass per
SE block to sum its input over every tile's owned area, then a last pass with the
four global means fixed. The result matches the untiled forward.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from middleware.src.services.media.gif_upscale.base import AlgorithmError, AlgorithmSpec
from middleware.src.services.media.gif_upscale.licenses import LICENSES
from middleware.src.services.media.gif_upscale.neural.realesrgan import _nearest_alpha
from middleware.src.services.media.gif_upscale.neural.realesrgan_photo import (
    _availability,
    _check_scale,
    _load_state,
    _prepare,
)
from middleware.src.services.media.gif_upscale.policy import WeightUnavailable
from middleware.src.services.media.gif_upscale.registry import register_algorithm
from middleware.src.services.media.gif_upscale.weights import job_progress, resolve, sha_for

# Input pixels per tile side. A multiple of 4 keeps every stride-2 stage in phase.
_TILE = 256
# The reflect pad inside the network must be smaller than the frame.
_MIN_SIDE = 24


class _Captured(Exception):
    def __init__(self, tensor: torch.Tensor):
        super().__init__()
        self.tensor = tensor


class SEBlock(nn.Module):
    """Squeeze-excitation. ``mean`` fixes the squeeze for tiling; ``capture`` hands back the input."""

    def __init__(self, channels: int, reduction: int = 8):
        super().__init__()
        self.conv1 = nn.Conv2d(channels, channels // reduction, 1, 1, 0, bias=True)
        self.conv2 = nn.Conv2d(channels // reduction, channels, 1, 1, 0, bias=True)
        self.mean: torch.Tensor | None = None
        self.capture = False

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if self.capture:
            raise _Captured(x)
        mean = self.mean if self.mean is not None else x.float().mean(dim=(2, 3), keepdim=True).to(x.dtype)
        gate = torch.sigmoid(self.conv2(F.relu(self.conv1(mean))))
        return x * gate


class UNetConv(nn.Module):
    def __init__(self, in_channels: int, mid_channels: int, out_channels: int, se: bool):
        super().__init__()
        self.conv = nn.Sequential(
            nn.Conv2d(in_channels, mid_channels, 3, 1, 0),
            nn.LeakyReLU(0.1),
            nn.Conv2d(mid_channels, out_channels, 3, 1, 0),
            nn.LeakyReLU(0.1),
        )
        self.seblock = SEBlock(out_channels) if se else None

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        z = self.conv(x)
        return self.seblock(z) if self.seblock is not None else z


class UNet1(nn.Module):
    """``bottom=(kernel, stride, padding)`` of the closing deconv: (4, 2, 3) for 2x/4x, (5, 3, 2) for 3x."""

    def __init__(self, in_channels: int, out_channels: int, bottom: tuple[int, int, int]):
        super().__init__()
        self.conv1 = UNetConv(in_channels, 32, 64, se=False)
        self.conv1_down = nn.Conv2d(64, 64, 2, 2, 0)
        self.conv2 = UNetConv(64, 128, 64, se=True)
        self.conv2_up = nn.ConvTranspose2d(64, 64, 2, 2, 0)
        self.conv3 = nn.Conv2d(64, 64, 3, 1, 0)
        self.conv_bottom = nn.ConvTranspose2d(64, out_channels, *bottom)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x1 = self.conv1(x)
        x2 = F.leaky_relu(self.conv1_down(x1), 0.1)
        x1 = F.pad(x1, (-4, -4, -4, -4))
        x2 = F.leaky_relu(self.conv2_up(self.conv2(x2)), 0.1)
        x3 = F.leaky_relu(self.conv3(x1 + x2), 0.1)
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
        x2 = F.leaky_relu(self.conv1_down(x1), 0.1)
        x1 = F.pad(x1, (-16, -16, -16, -16))
        x2 = self.conv2(x2)
        x3 = F.leaky_relu(self.conv2_down(x2), 0.1)
        x2 = F.pad(x2, (-4, -4, -4, -4))
        x3 = F.leaky_relu(self.conv3_up(self.conv3(x3)), 0.1)
        x4 = F.leaky_relu(self.conv4_up(self.conv4(x2 + x3)), 0.1)
        x5 = F.leaky_relu(self.conv5(x1 + x4), 0.1)
        return self.conv_bottom(x5)


class UpCunet(nn.Module):
    """UpCunet2x / 3x / 4x. ``body`` runs on an input already reflect-padded by ``pad_input``.

    ``se_ratios`` is each SE block's feature resolution relative to the padded input,
    in forward order; the tiler uses it to map tile boundaries onto feature maps.
    """

    scale: int
    pad: int
    multiple: int
    se_ratios: tuple[Fraction, ...]

    def pad_input(self, x: torch.Tensor) -> torch.Tensor:
        _, _, height, width = x.shape
        m = self.multiple
        extra_h = -height % m
        extra_w = -width % m
        return F.pad(x, (self.pad, self.pad + extra_w, self.pad, self.pad + extra_h), mode="reflect")

    def body(self, padded: torch.Tensor) -> torch.Tensor:
        raise NotImplementedError

    def finish(self, out: torch.Tensor, source: torch.Tensor) -> torch.Tensor:
        return out

    def se_blocks(self) -> list[SEBlock]:
        return [
            self.unet1.conv2.seblock,
            self.unet2.conv2.seblock,
            self.unet2.conv3.seblock,
            self.unet2.conv4.seblock,
        ]

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        _, _, height, width = x.shape
        grown = _grow(x)
        out = self.body(self.pad_input(grown))[:, :, : height * self.scale, : width * self.scale]
        return self.finish(out, x)


class UpCunet2x(UpCunet):
    scale, pad, multiple = 2, 18, 2
    se_ratios = (Fraction(1, 2), Fraction(1), Fraction(1, 2), Fraction(1))

    def __init__(self, in_channels: int = 3, out_channels: int = 3):
        super().__init__()
        self.unet1 = UNet1(in_channels, out_channels, (4, 2, 3))
        self.unet2 = UNet2(in_channels, out_channels)

    def body(self, padded: torch.Tensor) -> torch.Tensor:
        x = self.unet1(padded)
        return self.unet2(x) + F.pad(x, (-20, -20, -20, -20))


class UpCunet3x(UpCunet):
    scale, pad, multiple = 3, 14, 4
    se_ratios = (Fraction(1, 2), Fraction(3, 2), Fraction(3, 4), Fraction(3, 2))

    def __init__(self, in_channels: int = 3, out_channels: int = 3):
        super().__init__()
        self.unet1 = UNet1(in_channels, out_channels, (5, 3, 2))
        self.unet2 = UNet2(in_channels, out_channels)

    def body(self, padded: torch.Tensor) -> torch.Tensor:
        x = self.unet1(padded)
        return self.unet2(x) + F.pad(x, (-20, -20, -20, -20))


class UpCunet4x(UpCunet):
    scale, pad, multiple = 4, 19, 2
    se_ratios = (Fraction(1, 2), Fraction(1), Fraction(1, 2), Fraction(1))

    def __init__(self, in_channels: int = 3, out_channels: int = 3):
        super().__init__()
        self.unet1 = UNet1(in_channels, 64, (4, 2, 3))
        self.unet2 = UNet2(64, 64)
        self.ps = nn.PixelShuffle(2)
        self.conv_final = nn.Conv2d(64, 4 * out_channels, 3, 1, padding=0, bias=True)

    def body(self, padded: torch.Tensor) -> torch.Tensor:
        x = self.unet1(padded)
        x = self.conv_final(self.unet2(x) + F.pad(x, (-20, -20, -20, -20)))
        return self.ps(F.pad(x, (-1, -1, -1, -1)))

    def finish(self, out: torch.Tensor, source: torch.Tensor) -> torch.Tensor:
        return out + F.interpolate(source, scale_factor=4, mode="nearest")


def _grow(x: torch.Tensor) -> torch.Tensor:
    """Edge-extend tiny frames (GIF stickers) so the network's reflect pad is legal."""
    _, _, height, width = x.shape
    grow_h = max(0, _MIN_SIDE - height)
    grow_w = max(0, _MIN_SIDE - width)
    if not (grow_h or grow_w):
        return x
    return F.pad(x, (0, grow_w, 0, grow_h), mode="replicate")


def _cuts(length: int, tile: int) -> list[tuple[int, int]]:
    edges = list(range(0, length, tile)) + [length]
    return list(zip(edges[:-1], edges[1:], strict=True))


def forward_tiled(model: UpCunet, x: torch.Tensor, tile: int | None = None) -> torch.Tensor:
    """``model(x)`` computed ``tile`` input pixels at a time, with the SE squeezes taken globally.

    Tiles cut the reflect-padded input at multiples of 4, each with ``model.pad`` real
    pixels of context per side, so every feature a tile computes equals the untiled one.
    """
    tile = _TILE if tile is None else tile
    if tile % 4:
        raise ValueError(f"Real-CUGAN tile size must be a multiple of 4, got {tile}")
    _, _, height, width = x.shape
    if max(height, width) <= tile:
        return model(x)
    padded = model.pad_input(_grow(x))
    pad, scale = model.pad, model.scale
    core_h = padded.shape[2] - 2 * pad
    core_w = padded.shape[3] - 2 * pad
    tiles = [(ry, rx) for ry in _cuts(core_h, tile) for rx in _cuts(core_w, tile)]

    def patch(ry: tuple[int, int], rx: tuple[int, int]) -> torch.Tensor:
        return padded[:, :, ry[0] : ry[1] + 2 * pad, rx[0] : rx[1] + 2 * pad]

    blocks = model.se_blocks()
    try:
        for block, ratio in zip(blocks, model.se_ratios, strict=True):
            block.capture = True
            total = None
            count = 0
            for ry, rx in tiles:
                try:
                    model.body(patch(ry, rx))
                except _Captured as captured:
                    feature = captured.tensor
                else:  # pragma: no cover - every SE block sits inside body
                    raise RuntimeError("Real-CUGAN SE block was not reached")
                # A tile owns its core; the last tile in a row or column also owns the tail.
                own_h = feature.shape[2] if ry[1] == core_h else _owned(ry, ratio)
                own_w = feature.shape[3] if rx[1] == core_w else _owned(rx, ratio)
                part = feature[:, :, :own_h, :own_w].double().sum(dim=(2, 3), keepdim=True)
                total = part if total is None else total + part
                count += own_h * own_w
            block.capture = False
            block.mean = (total / count).to(padded.dtype)
        out = torch.zeros(
            (x.shape[0], _out_channels(model), core_h * scale, core_w * scale),
            dtype=torch.float32,
            device=padded.device,
        )
        for ry, rx in tiles:
            out[:, :, ry[0] * scale : ry[1] * scale, rx[0] * scale : rx[1] * scale] = model.body(patch(ry, rx))
    finally:
        for block in blocks:
            block.capture = False
            block.mean = None
    return model.finish(out[:, :, : height * scale, : width * scale], x)


def _owned(span: tuple[int, int], ratio: Fraction) -> int:
    size = (span[1] - span[0]) * ratio
    if size.denominator != 1:
        raise ValueError(f"Real-CUGAN tile edge {span} does not land on the feature grid")
    return int(size)


def _out_channels(model: UpCunet) -> int:
    if isinstance(model, UpCunet4x):
        return model.conv_final.out_channels // 4
    return model.unet2.conv_bottom.out_channels


@dataclass(frozen=True)
class _Model:
    algorithm_id: str
    filename: str
    scale: float
    vram_mb: int
    detail: str
    build: Callable[[], UpCunet]


def _infer(model: UpCunet, frames: list[np.ndarray], spec: _Model) -> list[np.ndarray]:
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
                pred = forward_tiled(model, tensor).float().cpu().squeeze(0).clamp(0, 1).numpy()
                color = np.transpose(pred, (1, 2, 0)).astype(np.float32, copy=False)
                alpha = _nearest_alpha(array[:, :, 3], color.shape[0], color.shape[1])
                output.append(np.dstack([color, alpha]).astype(np.float32, copy=False))
    finally:
        model.to("cpu")
    return output


def _upscale(spec: _Model, frames: list[np.ndarray], scale: float, opts: dict) -> list[np.ndarray]:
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
        model = spec.build()
        try:
            model.load_state_dict(_load_state(path, spec), strict=True)
        except (RuntimeError, ValueError) as exc:
            raise AlgorithmError(
                f"{spec.algorithm_id} weights in {spec.filename} do not match the network: {exc}"
            ) from exc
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
            family="real-cugan",
            content="anime",
            kind="neural",
            supports_scale=frozenset({spec.scale}),
            supports_downscale=False,
            needs_gpu=True,
            vram_mb_estimate=spec.vram_mb,
            license=LICENSES["real-cugan"].spdx,
            weights_sha256=sha_for(spec.filename),
            containers=("gif", "still"),
            available=available,
        ),
        upscale,
    )


# Upstream ships fewer levels at 3x and 4x. Conservative is the default id: it alters line art least.
LEVELS: dict[int, tuple[str, ...]] = {
    2: ("conservative", "no-denoise", "denoise1x", "denoise2x", "denoise3x"),
    3: ("conservative", "no-denoise", "denoise3x"),
    4: ("conservative", "no-denoise", "denoise3x"),
}
_BUILD: dict[int, Callable[[], UpCunet]] = {2: UpCunet2x, 3: UpCunet3x, 4: UpCunet4x}
# Peak at a 256 px tile in fp32; the 4x head works on 64 channels at 2x.
_VRAM_MB = {2: 1200, 3: 1400, 4: 1600}


def algorithm_id(scale: int, level: str) -> str:
    return f"realcugan-{scale}x" if level == "conservative" else f"realcugan-{scale}x-{level}"


MODELS: tuple[_Model, ...] = tuple(
    _Model(
        algorithm_id=algorithm_id(scale, level),
        filename=f"up{scale}x-latest-{level}.pth",
        scale=float(scale),
        vram_mb=_VRAM_MB[scale],
        detail=f"UpCunet{scale}x {level}",
        build=_BUILD[scale],
    )
    for scale, levels in LEVELS.items()
    for level in levels
)

for _model in MODELS:
    _bind(_model)
