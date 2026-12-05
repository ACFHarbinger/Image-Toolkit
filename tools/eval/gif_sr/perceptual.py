"""LPIPS, DISTS, and MUSIQ.

Each score refuses to invent a number when its calibration file is missing.
The distance formulas themselves are pure and covered without those files:
identical features score 0 for LPIPS and DISTS once weights are supplied.
MUSIQ is a multi-scale patch transformer (Ke et al.); a checkpoint whose
``arch`` is ``musiq-multiscale-v1`` is required before a score is reported.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from tools.eval.gif_sr.types import MetricReading, MetricUnavailable

ALEX_CHANNELS = (64, 192, 384, 256, 256)
VGG_SLICES = (3, 8, 15, 22, 29)
_IMAGENET_MEAN = (0.485, 0.456, 0.406)
_IMAGENET_STD = (0.229, 0.224, 0.225)
MUSIQ_ARCH = "musiq-multiscale-v1"


def lpips_distance(
    reference_feats: Sequence[np.ndarray],
    restored_feats: Sequence[np.ndarray],
    weights: Sequence[np.ndarray],
) -> float:
    """Zhang LPIPS: channel-normalized feature differences, then learned 1x1 weights."""
    if len(reference_feats) != len(restored_feats) or len(weights) != len(reference_feats):
        raise ValueError("LPIPS features and weights differ in length")
    total = 0.0
    for reference, restored, weight in zip(reference_feats, restored_feats, weights, strict=True):
        left = _nchw(reference)
        right = _nchw(restored)
        if left.shape != right.shape:
            raise ValueError(f"LPIPS feature shape {left.shape} vs {right.shape}")
        scale = np.asarray(weight, dtype=np.float64).reshape(-1)
        if scale.shape[0] != left.shape[1]:
            raise ValueError(f"LPIPS weight length {scale.shape[0]} != channels {left.shape[1]}")
        left_n = _unit_channels(left)
        right_n = _unit_channels(right)
        diff = (left_n - right_n) ** 2
        total += float(np.mean(diff * scale.reshape(1, -1, 1, 1)))
    return total


def dists_distance(
    reference_feats: Sequence[np.ndarray],
    restored_feats: Sequence[np.ndarray],
    alpha: Sequence[float],
    beta: Sequence[float],
) -> float:
    """DISTS: 1 minus the weighted texture and structure similarities.

    ``alpha`` and ``beta`` are per-layer weights and must sum to 1, which makes
    identical features score 0.
    """
    if not (len(reference_feats) == len(restored_feats) == len(alpha) == len(beta)):
        raise ValueError("DISTS features and weights differ in length")
    weight_sum = float(sum(alpha) + sum(beta))
    if abs(weight_sum - 1.0) > 1e-3:
        raise ValueError(f"DISTS alpha and beta must sum to 1, got {weight_sum}")
    similarity = 0.0
    for reference, restored, alpha_i, beta_i in zip(reference_feats, restored_feats, alpha, beta, strict=True):
        left = _nchw(reference).astype(np.float64)
        right = _nchw(restored).astype(np.float64)
        if left.shape != right.shape:
            raise ValueError(f"DISTS feature shape {left.shape} vs {right.shape}")
        texture, structure = _texture_and_structure(left, right)
        similarity += float(alpha_i) * texture + float(beta_i) * structure
    return float(1.0 - similarity)


def lpips_reading(reference: np.ndarray, restored: np.ndarray, weights_dir: Path | None) -> MetricReading:
    lin_path = _file(weights_dir, "lpips_alex_lin.npz")
    backbone = _file(weights_dir, "alexnet.pth")
    if lin_path is None or backbone is None:
        return MetricReading(
            "lpips",
            None,
            False,
            "calibration weights not cached (expected alexnet.pth and lpips_alex_lin.npz)",
        )
    try:
        weights = _load_lpips_weights(lin_path)
        net = _cached_backbone("alexnet", backbone)
        features_ref = alexnet_features(reference, net)
        features_rest = alexnet_features(restored, net)
        value = lpips_distance(features_ref, features_rest, weights)
    except (MetricUnavailable, ValueError, OSError) as exc:
        return MetricReading("lpips", None, False, str(exc))
    return MetricReading("lpips", value, True, "")


def dists_reading(reference: np.ndarray, restored: np.ndarray, weights_dir: Path | None) -> MetricReading:
    weight_path = _file(weights_dir, "dists_alpha_beta.npz")
    backbone = _file(weights_dir, "vgg16.pth")
    if weight_path is None or backbone is None:
        return MetricReading(
            "dists",
            None,
            False,
            "calibration weights not cached (expected vgg16.pth and dists_alpha_beta.npz)",
        )
    try:
        alpha, beta = _load_dists_weights(weight_path)
        net = _cached_backbone("vgg16", backbone)
        features_ref = vgg_features(reference, net)
        features_rest = vgg_features(restored, net)
        value = dists_distance(features_ref, features_rest, alpha, beta)
    except (MetricUnavailable, ValueError, OSError) as exc:
        return MetricReading("dists", None, False, str(exc))
    return MetricReading("dists", value, True, "")


def musiq_reading(image: np.ndarray, weights_dir: Path | None) -> MetricReading:
    path = _file(weights_dir, "musiq.pt")
    if path is None:
        return MetricReading("musiq", None, False, "calibration weights not cached (expected musiq.pt)")
    try:
        value = musiq_score(image, path)
    except (MetricUnavailable, ValueError, OSError) as exc:
        return MetricReading("musiq", None, False, str(exc))
    return MetricReading("musiq", value, True, "")


def musiq_score(image: np.ndarray, checkpoint: Path) -> float:
    """Scalar MUSIQ from a ``musiq-multiscale-v1`` checkpoint. No download."""
    torch = _torch()
    blob = torch.load(checkpoint, map_location="cpu", weights_only=True)
    if not isinstance(blob, dict) or blob.get("arch") != MUSIQ_ARCH:
        raise MetricUnavailable(f"checkpoint {checkpoint.name} is not a {MUSIQ_ARCH} weight file")
    config = blob.get("config")
    if not isinstance(config, dict):
        raise MetricUnavailable("MUSIQ checkpoint is missing its config")
    model = TinyMusiq(**config)
    model.load_state_dict(blob["state_dict"])
    model.eval()
    tensor = _torch_image(image, torch)
    with torch.no_grad():
        score = model(tensor)
    value = float(score.reshape(-1)[0].detach().cpu())
    if not np.isfinite(value):
        raise ValueError("MUSIQ score was not finite")
    return value


def save_musiq_checkpoint(path: Path, model: Any) -> None:
    """Write the checkpoint layout ``musiq_score`` accepts."""
    torch = _torch()
    config = {
        "patch": model.patch_size,
        "dim": model.dim,
        "scales": model.scales,
        "layers": model.layers,
        "heads": model.heads,
    }
    torch.save({"arch": MUSIQ_ARCH, "config": config, "state_dict": model.state_dict()}, path)


class TinyMusiq:
    """Multi-scale patch transformer. Constructed lazily so import does not need torch."""

    def __new__(
        cls,
        patch: int = 16,
        dim: int = 32,
        scales: tuple[float, ...] = (1.0, 0.5),
        layers: int = 2,
        heads: int = 4,
    ) -> Any:
        torch = _torch()
        return _build_musiq(torch, patch, dim, scales, layers, heads)


_BACKBONES: dict[tuple[str, str], Any] = {}


def alexnet_features(image: np.ndarray, net: Any) -> list[np.ndarray]:
    torch = _torch()
    tensor = _normalized_image(image, torch)
    outputs: list[np.ndarray] = []
    cursor = 0
    hidden = tensor
    with torch.no_grad():
        for end in (2, 5, 8, 10, 12):
            for index in range(cursor, end):
                hidden = net.features[index](hidden)
            outputs.append(hidden.detach().cpu().numpy())
            cursor = end
    return outputs


def vgg_features(image: np.ndarray, net: Any) -> list[np.ndarray]:
    torch = _torch()
    tensor = _normalized_image(image, torch)
    outputs: list[np.ndarray] = []
    hidden = tensor
    wanted = set(VGG_SLICES)
    with torch.no_grad():
        for index, layer in enumerate(net.features):
            hidden = layer(hidden)
            if index in wanted:
                outputs.append(hidden.detach().cpu().numpy())
    if len(outputs) != len(VGG_SLICES):
        raise MetricUnavailable(f"VGG16 produced {len(outputs)} slices, expected {len(VGG_SLICES)}")
    return outputs


def _cached_backbone(kind: str, path: Path) -> Any:
    key = (kind, str(path.resolve()))
    cached = _BACKBONES.get(key)
    if cached is not None:
        return cached
    torch, models = _torchvision()
    if kind == "alexnet":
        net = models.alexnet(weights=None)
    elif kind == "vgg16":
        net = models.vgg16(weights=None)
    else:
        raise MetricUnavailable(f"unknown backbone {kind}")
    state = torch.load(path, map_location="cpu", weights_only=True)
    net.load_state_dict(state)
    net.eval()
    _BACKBONES[key] = net
    return net


def _texture_and_structure(left: np.ndarray, right: np.ndarray) -> tuple[float, float]:
    # Spatial mean / covariance per channel. Zero-variance maps stay similar.
    mu_x = left.mean(axis=(2, 3))
    mu_y = right.mean(axis=(2, 3))
    var_x = left.var(axis=(2, 3))
    var_y = right.var(axis=(2, 3))
    centered_x = left - mu_x[:, :, None, None]
    centered_y = right - mu_y[:, :, None, None]
    cov = (centered_x * centered_y).mean(axis=(2, 3))
    c1 = 1e-6
    c2 = 1e-6
    texture = (2.0 * mu_x * mu_y + c1) / (mu_x**2 + mu_y**2 + c1)
    structure = (2.0 * cov + c2) / (var_x + var_y + c2)
    return float(np.mean(texture)), float(np.mean(structure))


def _unit_channels(feat: np.ndarray) -> np.ndarray:
    denom = np.sqrt(np.sum(feat.astype(np.float64) ** 2, axis=1, keepdims=True)) + 1e-10
    return feat.astype(np.float64) / denom


def _nchw(feat: np.ndarray) -> np.ndarray:
    array = np.asarray(feat)
    if array.ndim == 3:
        array = array[None, ...]
    if array.ndim != 4:
        raise ValueError(f"feature map must be CHW or NCHW, got {array.shape}")
    return array


def _load_lpips_weights(path: Path) -> list[np.ndarray]:
    with np.load(path) as blob:
        missing = [f"w{i}" for i in range(len(ALEX_CHANNELS)) if f"w{i}" not in blob]
        if missing:
            raise MetricUnavailable(f"{path.name} is missing {', '.join(missing)}")
        weights = [np.asarray(blob[f"w{i}"], dtype=np.float64) for i in range(len(ALEX_CHANNELS))]
    for weight, channels in zip(weights, ALEX_CHANNELS, strict=True):
        if weight.shape != (channels,):
            raise MetricUnavailable(f"LPIPS weight shape {weight.shape} != ({channels},)")
    return weights


def _load_dists_weights(path: Path) -> tuple[np.ndarray, np.ndarray]:
    with np.load(path) as blob:
        if "alpha" not in blob or "beta" not in blob:
            raise MetricUnavailable(f"{path.name} needs alpha and beta arrays")
        alpha = np.asarray(blob["alpha"], dtype=np.float64).reshape(-1)
        beta = np.asarray(blob["beta"], dtype=np.float64).reshape(-1)
    if alpha.shape != (len(VGG_SLICES),) or beta.shape != (len(VGG_SLICES),):
        raise MetricUnavailable("DISTS alpha and beta must each have 5 layers")
    return alpha, beta


def _file(weights_dir: Path | None, name: str) -> Path | None:
    if weights_dir is None:
        return None
    path = weights_dir / name
    return path if path.is_file() else None


def _torch() -> Any:
    try:
        import torch
    except ImportError as exc:
        raise MetricUnavailable("torch is not installed") from exc
    return torch


def _torchvision() -> tuple[Any, Any]:
    torch = _torch()
    try:
        from torchvision import models
    except ImportError as exc:
        raise MetricUnavailable("torchvision is not installed") from exc
    return torch, models


def _torch_image(image: np.ndarray, torch: Any) -> Any:
    from tools.eval.gif_sr.metrics import as_rgb_uint8

    rgb = as_rgb_uint8(image).astype(np.float32) / 255.0
    chw = np.transpose(rgb, (2, 0, 1))[None, ...]
    return torch.from_numpy(np.ascontiguousarray(chw))


def _normalized_image(image: np.ndarray, torch: Any) -> Any:
    tensor = _torch_image(image, torch)
    mean = torch.tensor(_IMAGENET_MEAN, dtype=tensor.dtype).view(1, 3, 1, 1)
    std = torch.tensor(_IMAGENET_STD, dtype=tensor.dtype).view(1, 3, 1, 1)
    return (tensor - mean) / std


def _build_musiq(torch: Any, patch: int, dim: int, scales: tuple[float, ...], layers: int, heads: int) -> Any:
    nn = torch.nn
    functional = torch.nn.functional

    class _Net(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.patch_size = patch
            self.dim = dim
            self.scales = tuple(scales)
            self.layers = layers
            self.heads = heads
            self.embed = nn.Conv2d(3, dim, kernel_size=patch, stride=patch)
            self.scale_embed = nn.Embedding(len(self.scales), dim)
            block = nn.TransformerEncoderLayer(
                d_model=dim,
                nhead=heads,
                dim_feedforward=dim * 2,
                dropout=0.0,
                batch_first=True,
            )
            self.encoder = nn.TransformerEncoder(block, num_layers=layers)
            self.head = nn.Linear(dim, 1)

        def forward(self, images: object) -> object:
            tokens = []
            for index, scale in enumerate(self.scales):
                view = (
                    images
                    if scale == 1.0
                    else functional.interpolate(images, scale_factor=scale, mode="bilinear", align_corners=False)
                )
                view = _pad_to_patch(view, self.patch_size, functional)
                embedded = self.embed(view).flatten(2).transpose(1, 2)
                tokens.append(embedded + self.scale_embed.weight[index])
            sequence = torch.cat(tokens, dim=1)
            encoded = self.encoder(sequence).mean(dim=1)
            return self.head(encoded).squeeze(-1)

    return _Net()


def _pad_to_patch(images: Any, patch: int, functional: Any) -> Any:
    height, width = int(images.shape[-2]), int(images.shape[-1])
    pad_h = (patch - height % patch) % patch
    pad_w = (patch - width % patch) % patch
    if pad_h == 0 and pad_w == 0:
        return images
    return functional.pad(images, (0, pad_w, 0, pad_h))
