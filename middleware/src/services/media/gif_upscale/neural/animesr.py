"""AnimeSR v2 (TencentARC, Apache-2.0): a unidirectional recurrent 4x anime video model (#1141).

Plain-torch port of upstream ``animesr/archs/vsr_arch.py``; key names match the
published checkpoint so it loads strictly. Each step sees the previous, current
and next frame plus the previous SR output and hidden state, so the backend is
``temporal`` and gets the whole clip in one call.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from middleware.src.services.media.gif_upscale.base import AlgorithmError, AlgorithmSpec
from middleware.src.services.media.gif_upscale.neural.realesrgan import _nearest_alpha
from middleware.src.services.media.gif_upscale.policy import WeightUnavailable, weights_policy
from middleware.src.services.media.gif_upscale.registry import register_algorithm
from middleware.src.services.media.gif_upscale.tiling import _is_out_of_memory, _weights
from middleware.src.services.media.gif_upscale.weights import WEIGHTS, is_cached, job_progress, resolve, sha_for

ALGORITHM_ID = "animesr-4x"
FILENAME = "AnimeSR_v2.pth"
SCALE = 4
# Two stride-2 convs: the s2/s4 maps only line up with s1 on a multiple of 4.
_MULTIPLE = 4
_VRAM_MB = 1500
_TILE = 256
_OVERLAP = 32
_MIN_TILE = 64


class ResidualBlockNoBN(nn.Module):
    def __init__(self, num_feat: int = 64) -> None:
        super().__init__()
        self.conv1 = nn.Conv2d(num_feat, num_feat, 3, 1, 1, bias=True)
        self.conv2 = nn.Conv2d(num_feat, num_feat, 3, 1, 1, bias=True)
        self.relu = nn.ReLU(inplace=True)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return x + self.conv2(self.relu(self.conv1(x)))


class RightAlignMSConvResidualBlocks(nn.Module):
    """Residual stacks at 1, 1/2 and 1/4 scale, right-aligned so the coarse ones start late."""

    def __init__(
        self,
        num_in_ch: int = 3,
        num_state_ch: int = 64,
        num_out_ch: int = 64,
        num_block: Sequence[int] = (5, 3, 2),
    ) -> None:
        super().__init__()
        if len(num_block) != 3 or not num_block[0] >= num_block[1] >= num_block[2] >= 1:
            raise ValueError(f"num_block must be three non-increasing positive counts, got {num_block!r}")
        self.num_block = tuple(num_block)
        self.conv_s1_first = nn.Sequential(
            nn.Conv2d(num_in_ch, num_state_ch, 3, 1, 1, bias=True), nn.LeakyReLU(0.1, inplace=True)
        )
        self.conv_s2_first = nn.Sequential(
            nn.Conv2d(num_state_ch, num_state_ch, 3, 2, 1, bias=True), nn.LeakyReLU(0.1, inplace=True)
        )
        self.conv_s4_first = nn.Sequential(
            nn.Conv2d(num_state_ch, num_state_ch, 3, 2, 1, bias=True), nn.LeakyReLU(0.1, inplace=True)
        )
        self.body_s1_first = nn.ModuleList(ResidualBlockNoBN(num_state_ch) for _ in range(num_block[0]))
        self.body_s2_first = nn.ModuleList(ResidualBlockNoBN(num_state_ch) for _ in range(num_block[1]))
        self.body_s4_first = nn.ModuleList(ResidualBlockNoBN(num_state_ch) for _ in range(num_block[2]))
        self.fusion = nn.Sequential(
            nn.Conv2d(3 * num_state_ch, 2 * num_out_ch, 3, 1, 1, bias=True),
            nn.LeakyReLU(0.1, inplace=True),
            nn.Conv2d(2 * num_out_ch, num_out_ch, 3, 1, 1, bias=True),
        )

    @staticmethod
    def _up(x: torch.Tensor, scale: int) -> torch.Tensor:
        return F.interpolate(x, scale_factor=scale, mode="bilinear", align_corners=False)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x_s1 = self.conv_s1_first(x)
        x_s2 = self.conv_s2_first(x_s1)
        x_s4 = self.conv_s4_first(x_s2)
        n1, n2, n4 = self.num_block
        started_s2 = started_s4 = False
        for i in range(n1):
            inp = x_s1
            if started_s2:
                inp = inp + self._up(x_s2, 2)
            if started_s4:
                inp = inp + self._up(x_s4, 4)
            x_s1 = self.body_s1_first[i](inp)
            if i >= n1 - n2:
                x_s2 = self.body_s2_first[i - n1 + n2](x_s2 + self._up(x_s4, 2) if started_s4 else x_s2)
                started_s2 = True
            if i >= n1 - n4:
                x_s4 = self.body_s4_first[i - n1 + n4](x_s4)
                started_s4 = True
        return self.fusion(torch.cat((x_s1, self._up(x_s2, 2), self._up(x_s4, 4)), dim=1))


def pixel_unshuffle(x: torch.Tensor, scale: int) -> torch.Tensor:
    """BasicSR's channel order, which the checkpoint was trained with."""
    b, c, hh, hw = x.size()
    h, w = hh // scale, hw // scale
    x_view = x.view(b, c, h, scale, w, scale)
    return x_view.permute(0, 1, 3, 5, 2, 4).reshape(b, c * scale * scale, h, w)


class MSRSWVSR(nn.Module):
    """Multi-scale, unidirectional recurrent, sliding-window VSR (AnimeSR generator)."""

    def __init__(self, num_feat: int = 64, num_block: Sequence[int] = (5, 3, 2), netscale: int = SCALE) -> None:
        super().__init__()
        self.num_feat = num_feat
        self.netscale = netscale
        hr = 3 * netscale * netscale
        self.recurrent_cell = RightAlignMSConvResidualBlocks(3 * 3 + hr + num_feat, num_feat, num_feat + hr, num_block)
        self.lrelu = nn.LeakyReLU(0.1)
        self.pixel_shuffle = nn.PixelShuffle(netscale)

    def cell(
        self, window: torch.Tensor, previous: torch.Tensor, state: torch.Tensor
    ) -> tuple[torch.Tensor, torch.Tensor]:
        """``window`` is prev|cur|next RGB on channels. Returns the SR frame (unclamped) and new state."""
        hr = 3 * self.netscale * self.netscale
        current = window[:, 3:6]
        out = self.recurrent_cell(torch.cat((window, pixel_unshuffle(previous, self.netscale), state), dim=1))
        image = self.pixel_shuffle(out[:, :hr]) + F.interpolate(
            current, scale_factor=self.netscale, mode="bilinear", align_corners=False
        )
        return image, self.lrelu(out[:, hr:])

    def forward(self, clip: torch.Tensor) -> torch.Tensor:
        """``clip`` is (B, N, 3, H, W); H and W must be multiples of 4."""
        n = clip.shape[1]
        previous = clip.new_zeros(clip.shape[0], 3, clip.shape[3] * self.netscale, clip.shape[4] * self.netscale)
        state = clip.new_zeros(clip.shape[0], self.num_feat, clip.shape[3], clip.shape[4])
        outputs = []
        for i in range(n):
            window = torch.cat((clip[:, max(i - 1, 0)], clip[:, i], clip[:, min(i + 1, n - 1)]), dim=1)
            previous, state = self.cell(window, previous, state)
            outputs.append(previous)
        return torch.stack(outputs, dim=1)


def build_model() -> MSRSWVSR:
    return MSRSWVSR(num_feat=64, num_block=(5, 3, 2), netscale=SCALE)


def _availability() -> tuple[bool, str]:
    try:
        policy = weights_policy()
    except ValueError as exc:
        return False, str(exc)
    if is_cached(FILENAME):
        return True, ""
    if policy == "offline":
        return False, (
            f"{ALGORITHM_ID} weights are not cached ({FILENAME}, MSRSWVSR) and gif_upscale.weights_policy is offline."
        )
    return True, f"{FILENAME} ({WEIGHTS[FILENAME].size / 1e6:.0f} MB) downloads on first use."


def load_state(path: Path) -> dict:
    try:
        blob = torch.load(path, map_location="cpu", weights_only=True)
    except Exception as exc:
        raise AlgorithmError(f"{ALGORITHM_ID} could not read {FILENAME}: {exc}") from exc
    if isinstance(blob, dict) and ("params_ema" in blob or "params" in blob):
        blob = blob.get("params_ema", blob.get("params"))
    if not isinstance(blob, dict):
        raise AlgorithmError(f"{ALGORITHM_ID} weights in {FILENAME} are not a state dict.")
    return blob


def distinct_frames(rgb: Sequence[np.ndarray]) -> tuple[list[int], list[int]]:
    """Indices of frames whose RGB differs from the one before, and each frame's slot among them.

    GIF holds repeat a frame for timing; feeding the copy to the recurrence would
    redo the step and drift, so a held frame reuses the previous output instead.
    """
    keep: list[int] = []
    slot: list[int] = []
    for index, frame in enumerate(rgb):
        if not keep or not np.array_equal(frame, rgb[keep[-1]]):
            keep.append(index)
        slot.append(len(keep) - 1)
    return keep, slot


def aligned_spans(length: int, tile: int, overlap: int) -> list[tuple[int, int]]:
    """Tiles whose starts and ends are multiples of 4 (``length`` already is), sharing ``overlap``+ pixels.

    Aligned starts keep each tile's stride-2 grids on the untiled ones.
    """
    if length <= tile:
        return [(0, length)]
    step = tile - overlap - _MULTIPLE  # flooring a start can cost up to 3 pixels of overlap
    count = 1 + math.ceil((length - tile) / step)
    last = length - tile
    starts = [(index * last // (count - 1)) // _MULTIPLE * _MULTIPLE for index in range(count)]
    spans = [(start, start + tile) for start in starts]
    spans[-1] = (starts[-1], length)
    return spans


def upscale_clip(
    model: MSRSWVSR,
    rgb: Sequence[np.ndarray],
    *,
    device: torch.device | None = None,
    tile: int = _TILE,
    overlap: int = _OVERLAP,
    progress=None,
) -> list[np.ndarray]:
    """Run the recurrence over HxWx3 float frames and return (4H)x(4W)x3 frames in 0..1.

    Each spatial tile keeps its own previous output and hidden state for the whole
    clip; the frame loop is outermost so a cancel check runs between frames.
    """
    if tile % _MULTIPLE or tile <= overlap + _MULTIPLE:
        raise ValueError(f"tile must be a multiple of {_MULTIPLE} above overlap + {_MULTIPLE}, got {tile}")
    device = device or torch.device("cpu")
    height, width = rgb[0].shape[:2]
    pad_h, pad_w = -height % _MULTIPLE, -width % _MULTIPLE
    tensors = []
    for frame in rgb:
        tensor = torch.from_numpy(np.ascontiguousarray(frame.transpose(2, 0, 1), dtype=np.float32)).unsqueeze(0)
        if pad_h or pad_w:
            # Replicate, not reflect: reflect needs the pad below the frame size.
            tensor = F.pad(tensor, (0, pad_w, 0, pad_h), mode="replicate")
        tensors.append(tensor)
    full_h, full_w = height + pad_h, width + pad_w
    rows = aligned_spans(full_h, tile, overlap)
    cols = aligned_spans(full_w, tile, overlap)
    row_weights = [torch.from_numpy(w) for w in _weights(rows, full_h, overlap, SCALE)]
    col_weights = [torch.from_numpy(w) for w in _weights(cols, full_w, overlap, SCALE)]
    carried: dict[tuple[int, int], tuple[torch.Tensor, torch.Tensor]] = {}
    count = len(tensors)
    outputs: list[np.ndarray] = []
    for index in range(count):
        if progress is not None:
            progress(index, count)
        window_full = torch.cat((tensors[max(index - 1, 0)], tensors[index], tensors[min(index + 1, count - 1)]), dim=1)
        frame_out = torch.zeros((3, full_h * SCALE, full_w * SCALE), dtype=torch.float32)
        for r, (top, bottom) in enumerate(rows):
            for c, (left, right) in enumerate(cols):
                window = window_full[:, :, top:bottom, left:right].to(device)
                previous, state = carried.get((r, c)) or (
                    window.new_zeros(1, 3, (bottom - top) * SCALE, (right - left) * SCALE),
                    window.new_zeros(1, model.num_feat, bottom - top, right - left),
                )
                previous, state = model.cell(window, previous, state)
                carried[(r, c)] = (previous, state)
                blend = row_weights[r][:, None] * col_weights[c][None, :]
                frame_out[:, top * SCALE : bottom * SCALE, left * SCALE : right * SCALE] += (
                    previous[0].float().cpu() * blend
                )
        image = frame_out[:, : height * SCALE, : width * SCALE].clamp_(0, 1)
        outputs.append(image.permute(1, 2, 0).numpy().astype(np.float32, copy=False))
    return outputs


def _run(model: MSRSWVSR, frames: list[np.ndarray], opts: dict) -> list[np.ndarray]:
    for frame in frames:
        array = np.asarray(frame)
        if array.ndim != 3 or array.shape[2] != 4 or min(array.shape[:2]) < 1:
            raise AlgorithmError(f"{ALGORITHM_ID} expected HxWx4 frames, got {getattr(frame, 'shape', None)}")
        if array.shape[:2] != frames[0].shape[:2]:
            raise AlgorithmError(f"{ALGORITHM_ID} needs every frame the same size.")
    rgb = [np.asarray(frame[:, :, :3], dtype=np.float32) for frame in frames]
    keep, slot = distinct_frames(rgb)
    callback = ((opts or {}).get("params") or {}).get("progress")
    report = None
    if callable(callback):

        def report(done: int, _total: int) -> None:
            callback("scale", keep[done], len(frames))

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model.eval().to(device)
    tile = _TILE
    try:
        while True:
            try:
                with torch.no_grad():
                    colors = upscale_clip(model, [rgb[i] for i in keep], device=device, tile=tile, progress=report)
                break
            except Exception as exc:
                if tile <= _MIN_TILE or not _is_out_of_memory(exc):
                    raise
            # The tile state is per span, so a smaller tile restarts the clip.
            tile = max(_MIN_TILE, tile // 2)
    finally:
        model.to("cpu")
    output = []
    for frame, index in zip(frames, slot, strict=True):
        color = colors[index]
        alpha = _nearest_alpha(np.asarray(frame)[:, :, 3], color.shape[0], color.shape[1])
        output.append(np.dstack([color, alpha]).astype(np.float32, copy=False))
    return output


def _upscale(frames: list[np.ndarray], scale: float, opts: dict) -> list[np.ndarray]:
    ok, reason = _availability()
    if not ok:
        raise AlgorithmError(reason)
    try:
        factor = float(scale)
    except (TypeError, ValueError):
        factor = float("nan")
    if not abs(factor - SCALE) <= 1e-3:
        raise AlgorithmError(f"{ALGORITHM_ID} supports scale {float(SCALE)}, not {scale!r}.")
    if not frames:
        return []
    try:
        path = resolve(FILENAME, progress=job_progress(opts, len(frames)))
    except WeightUnavailable as exc:
        raise AlgorithmError(f"{ALGORITHM_ID}: {exc}") from exc
    from middleware.src.comfy_matrix import gpu_lease, try_admit

    owner = f"gif-upscale-{ALGORITHM_ID}"
    refusal = try_admit(owner, estimated_gb=_VRAM_MB / 1024, kind="generate")
    if refusal:
        raise AlgorithmError(refusal)
    try:
        model = build_model()
        state = load_state(path)
        try:
            model.load_state_dict(state, strict=True)
        except (RuntimeError, ValueError) as exc:
            raise AlgorithmError(f"{ALGORITHM_ID} weights in {FILENAME} do not match the network: {exc}") from exc
        return _run(model, frames, opts)
    finally:
        gpu_lease.release(owner)


register_algorithm(
    AlgorithmSpec(
        id=ALGORITHM_ID,
        family="animesr",
        content="anime",
        kind="neural",
        supports_scale=frozenset({float(SCALE)}),
        supports_downscale=False,
        needs_gpu=True,
        vram_mb_estimate=_VRAM_MB,
        license="Apache-2.0",
        weights_sha256=sha_for(FILENAME),
        available=_availability,
        containers=("gif", "still"),
        temporal=True,
    ),
    _upscale,
)
