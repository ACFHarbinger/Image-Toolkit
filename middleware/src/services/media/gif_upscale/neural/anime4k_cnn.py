"""Anime4K v4 CNN modes (bloc97, MIT) run from the upstream mpv GLSL shaders.

The shaders are the weights. Each pinned ``.glsl`` is fetched through
``weights.resolve`` and parsed at load time into plain torch convolutions, so no
converted copy lives in the repo. A pass reads named textures through
``go_N(x, y)`` / ``g_N`` macros (raw, ``max(x, 0)`` or ``max(-x, 0)``) and adds
``mat4(...) * macro`` terms. GLSL ``mat4`` is column-major, so ``a[4 * in + out]``
is the weight from input lane ``in`` to output lane ``out``. ``texOff`` clamps at
the border, so the convolutions replicate-pad.

Mode A / B chain like upstream's Fast presets (restore, x2, cheaper x2 for 4x);
``-hq`` uses L where upstream's HQ uses VL, and ``-lite`` is S throughout. Output
is exactly 2x/4x, so the AutoDownscalePre passes never fire and are left out. Clamp_Highlights is a 5x5
luma max of the source, a few lines of torch, so it has no file.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from middleware.src.services.media.gif_upscale.base import AlgorithmError, AlgorithmSpec
from middleware.src.services.media.gif_upscale.policy import WeightUnavailable, weights_policy
from middleware.src.services.media.gif_upscale.registry import register_algorithm
from middleware.src.services.media.gif_upscale.weights import WEIGHTS, is_cached, job_progress, resolve, sha_for

_DESC = re.compile(r"Conv-(\d+)x(\d+)x(\d+)x(\d+)$")
_DEFINE = re.compile(r"#define\s+(go?_\d+)(?:\(x_off,\s*y_off\))?\s+(.*)$")
_TEXTURE = re.compile(r"(\w+?)_tex(?:Off)?\(")
_TERM = re.compile(r"mat4\(([^)]*)\)\s*\*\s*(go?_\d+)(?:\(\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*\))?")
_BIAS = re.compile(r"result\s*\+=\s*vec4\(([^)]*)\)")
_CHANNEL = re.compile(r"float\s+c(\d)\s*=\s*(?:(\w+?)_tex\(|c(\d);)")
_LUMA = (0.299, 0.587, 0.114)


class ShaderParseError(AlgorithmError):
    """The GLSL is not the conv / depth-to-space layout this parser knows."""


@dataclass(frozen=True)
class ConvPass:
    desc: str
    save: str
    # (texture, mode): mode 0 reads raw, 1 is max(x, 0), -1 is max(-x, 0).
    inputs: tuple[tuple[str, int], ...]
    weight: np.ndarray  # (4, 4 * len(inputs), k, k), torch layout
    bias: np.ndarray  # (4,)
    residual: bool

    def declared_shape(self) -> tuple[int, int, int, int] | None:
        """(out, in, kh, kw) from the DESC suffix ``Conv-OUTxKHxKWxIN``."""
        match = _DESC.search(self.desc)
        if match is None:
            return None
        out, kh, kw, inp = (int(value) for value in match.groups())
        return out, inp, kh, kw

    def effective_shape(self) -> tuple[int, int, int, int]:
        """Weight shape without the all-zero alpha lane that 3-channel layers pad to vec4."""
        out = self.weight.shape[0]
        if out == 4 and not self.weight[3].any() and self.bias[3] == 0:
            out = 3
        live_inputs = int(np.count_nonzero(np.abs(self.weight).sum(axis=(0, 2, 3))))
        return out, live_inputs, self.weight.shape[2], self.weight.shape[3]


@dataclass(frozen=True)
class DepthToSpacePass:
    desc: str
    # Texture each output lane c0..c3 is pixel-shuffled from.
    sources: tuple[str, str, str, str]


@dataclass(frozen=True)
class Shader:
    name: str
    passes: tuple[ConvPass | DepthToSpacePass, ...]


def parse_shader(text: str, name: str = "shader") -> Shader:
    blocks = [block for block in text.split("//!DESC")[1:] if block.strip()]
    if not blocks:
        raise ShaderParseError(f"{name} has no //!DESC passes.")
    return Shader(name, tuple(_parse_pass(block, name) for block in blocks))


def _parse_pass(block: str, name: str) -> ConvPass | DepthToSpacePass:
    lines = block.splitlines()
    desc = lines[0].strip()
    directives: dict[str, list[str]] = {}
    for line in lines[1:]:
        if line.startswith("//!"):
            key, _, value = line[3:].partition(" ")
            directives.setdefault(key, []).append(value.strip())
    save = (directives.get("SAVE") or [""])[0]
    if desc.endswith("Depth-to-Space"):
        return _parse_depth_to_space(block, desc, name)
    if not _DESC.search(desc):
        raise ShaderParseError(f"{name}: unsupported pass {desc!r}.")
    macros: dict[str, tuple[str, int]] = {}
    for line in lines:
        match = _DEFINE.match(line.strip())
        if match is None:
            continue
        texture = _TEXTURE.search(match.group(2))
        if texture is None:
            raise ShaderParseError(f"{name}: {desc}: cannot read macro {match.group(1)}.")
        body = match.group(2).replace(" ", "")
        mode = -1 if body.startswith("(max(-(") else 1 if body.startswith("(max((") else 0
        macros[match.group(1)] = (texture.group(1), mode)
    order = sorted(macros, key=lambda macro: int(macro.split("_")[1]))
    terms = _TERM.findall(block)
    if not order or not terms:
        raise ShaderParseError(f"{name}: {desc} has no mat4 terms.")
    kernel = 1 if all(not x for _m, _n, x, _y in terms) else 3
    weight = np.zeros((4, 4 * len(order), kernel, kernel), dtype=np.float32)
    seen: set[tuple[str, int, int]] = set()
    half = kernel // 2
    for values, macro, x_off, y_off in terms:
        numbers = [float(value) for value in values.split(",")]
        if len(numbers) != 16 or macro not in macros:
            raise ShaderParseError(f"{name}: {desc}: bad term for {macro}.")
        dx = int(float(x_off or 0))
        dy = int(float(y_off or 0))
        key = (macro, dx, dy)
        if key in seen or abs(dx) > half or abs(dy) > half:
            raise ShaderParseError(f"{name}: {desc}: repeated or out-of-kernel term {key}.")
        seen.add(key)
        base = 4 * order.index(macro)
        block_weights = np.asarray(numbers, dtype=np.float32).reshape(4, 4)  # [in][out]
        weight[:, base : base + 4, dy + half, dx + half] = block_weights.T
    if len(seen) != len(order) * kernel * kernel:
        raise ShaderParseError(f"{name}: {desc}: {len(seen)} terms for {len(order)} inputs of {kernel}x{kernel}.")
    bias_match = _BIAS.search(block)
    if bias_match is None:
        raise ShaderParseError(f"{name}: {desc} has no bias.")
    bias = np.asarray([float(value) for value in bias_match.group(1).split(",")], dtype=np.float32)
    residual = re.search(r"return\s+result\s*\+\s*MAIN_tex\(MAIN_pos\)", block) is not None
    parsed = ConvPass(desc, save, tuple(macros[macro] for macro in order), weight, bias, residual)
    if parsed.effective_shape() != parsed.declared_shape():
        raise ShaderParseError(
            f"{name}: {desc} parsed as {parsed.effective_shape()}, declared {parsed.declared_shape()}."
        )
    return parsed


def _parse_depth_to_space(block: str, desc: str, name: str) -> DepthToSpacePass:
    lanes: dict[int, str] = {}
    for index, texture, copy_of in _CHANNEL.findall(block):
        lane = int(index)
        lanes[lane] = texture if texture else lanes.get(int(copy_of), "")
    if sorted(lanes) != [0, 1, 2, 3] or not all(lanes.values()):
        raise ShaderParseError(f"{name}: {desc}: cannot read output lanes.")
    if "MAIN_tex(MAIN_pos)" not in block:
        raise ShaderParseError(f"{name}: {desc} has no residual.")
    return DepthToSpacePass(desc, (lanes[0], lanes[1], lanes[2], lanes[3]))


# --- execution -------------------------------------------------------------------


def run_shader(shader: Shader, image, *, layers: dict | None = None):
    """Run one hook chain on ``image`` (1x4xHxW torch, RGB + 1). Returns the new MAIN."""
    import torch
    import torch.nn.functional as F

    textures: dict[str, torch.Tensor] = {"MAIN": image}
    compiled = layers if layers is not None else {}
    for index, step in enumerate(shader.passes):
        if isinstance(step, DepthToSpacePass):
            shuffled = {source: F.pixel_shuffle(textures[source], 2) for source in set(step.sources)}
            # pixel_shuffle of a 4-lane texture is the GLSL [i0.y * 2 + i0.x] pick.
            lanes = [shuffled[source] for source in step.sources]
            main = textures["MAIN"]
            upsampled = F.interpolate(main, scale_factor=2, mode="bilinear", align_corners=False)
            textures["MAIN"] = torch.cat(lanes, dim=1) + upsampled
            continue
        weight, bias = compiled.get(index) or _to_device(step, image.device)
        compiled[index] = (weight, bias)
        feeds = []
        for texture, mode in step.inputs:
            source = textures[texture]
            feeds.append(source if mode == 0 else torch.relu(source if mode > 0 else -source))
        stacked = torch.cat(feeds, dim=1)
        pad = weight.shape[-1] // 2
        if pad:
            stacked = F.pad(stacked, (pad, pad, pad, pad), mode="replicate")
        result = F.conv2d(stacked, weight, bias)
        if step.residual:
            result = result + textures["MAIN"]
        textures[step.save] = result
    return textures["MAIN"]


def _to_device(step: ConvPass, device):
    import torch

    return torch.from_numpy(step.weight).to(device), torch.from_numpy(step.bias).to(device)


def _luma(rgb):
    return rgb[:, 0:1] * _LUMA[0] + rgb[:, 1:2] * _LUMA[1] + rgb[:, 2:3] * _LUMA[2]


def highlight_ceiling(image):
    """Clamp_Highlights statistics: the 5x5 max luma of the source, edge-clamped."""
    import torch.nn.functional as F

    padded = F.pad(_luma(image), (2, 2, 2, 2), mode="replicate")
    return F.max_pool2d(padded, kernel_size=5, stride=1)


def clamp_highlights(image, ceiling):
    """Lower luma to the bilinear-sampled source ceiling by shifting all three channels."""
    import torch
    import torch.nn.functional as F

    if ceiling.shape[-2:] != image.shape[-2:]:
        ceiling = F.interpolate(ceiling, size=image.shape[-2:], mode="bilinear", align_corners=False)
    luma = _luma(image)
    over = luma - torch.minimum(luma, ceiling)
    return torch.cat([image[:, :3] - over, image[:, 3:]], dim=1)


# --- modes -----------------------------------------------------------------------


@dataclass(frozen=True)
class Mode:
    algorithm_id: str
    restore: str
    upscale: str
    second: str  # the cheaper x2 pass upstream adds for 4x
    detail: str


_MODES = (
    Mode(
        "anime4k-mode-a",
        "Anime4K_Restore_CNN_M.glsl",
        "Anime4K_Upscale_CNN_x2_M.glsl",
        "Anime4K_Upscale_CNN_x2_S.glsl",
        "Mode A: restore M, upscale M",
    ),
    Mode(
        "anime4k-mode-a-lite",
        "Anime4K_Restore_CNN_S.glsl",
        "Anime4K_Upscale_CNN_x2_S.glsl",
        "Anime4K_Upscale_CNN_x2_S.glsl",
        "Mode A: restore S, upscale S",
    ),
    Mode(
        "anime4k-mode-a-hq",
        "Anime4K_Restore_CNN_L.glsl",
        "Anime4K_Upscale_CNN_x2_L.glsl",
        "Anime4K_Upscale_CNN_x2_M.glsl",
        "Mode A: restore L, upscale L",
    ),
    Mode(
        "anime4k-mode-b",
        "Anime4K_Restore_CNN_Soft_M.glsl",
        "Anime4K_Upscale_CNN_x2_M.glsl",
        "Anime4K_Upscale_CNN_x2_S.glsl",
        "Mode B: soft restore M, upscale M",
    ),
    Mode(
        "anime4k-mode-b-hq",
        "Anime4K_Restore_CNN_Soft_L.glsl",
        "Anime4K_Upscale_CNN_x2_L.glsl",
        "Anime4K_Upscale_CNN_x2_M.glsl",
        "Mode B: soft restore L, upscale L",
    ),
)
MODES = {mode.algorithm_id: mode for mode in _MODES}
_SCALES = frozenset({2.0, 4.0})
# Source pixels. The widest chain reaches 7 (restore M) + 8 (upscale M) + 3 (4x pass,
# at 2x) + 2 (clamp window) = 20.
_TILE = 256
_TILE_PAD = 24

# (path, size, mtime_ns) -> parsed shader. Frame-by-frame jobs call upscale once per frame.
_PARSED: dict[tuple[str, int, int], Shader] = {}
_PARSED_LOCK = threading.Lock()


def files_for(mode: Mode, factor: int) -> tuple[str, ...]:
    files = (mode.restore, mode.upscale)
    return files + (mode.second,) if factor == 4 else files


def _availability(mode: Mode) -> tuple[bool, str]:
    try:
        policy = weights_policy()
    except ValueError as exc:
        return False, str(exc)
    needed = list(dict.fromkeys((mode.restore, mode.upscale, mode.second)))
    missing = [filename for filename in needed if not is_cached(filename)]
    if not missing:
        return True, ""
    if policy == "offline":
        return False, (
            f"{mode.algorithm_id} shaders are not cached ({', '.join(missing)}) "
            "and gif_upscale.weights_policy is offline."
        )
    size_kb = sum(WEIGHTS[filename].size for filename in missing) / 1e3
    return True, f"{len(missing)} Anime4K shader file(s) ({size_kb:.0f} KB) download on first use."


def load_shader(path: Path) -> Shader:
    stat = path.stat()
    key = (str(path.resolve()), stat.st_size, stat.st_mtime_ns)
    with _PARSED_LOCK:
        cached = _PARSED.get(key)
    if cached is not None:
        return cached
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise AlgorithmError(f"Could not read {path.name}: {exc}") from exc
    shader = parse_shader(text, path.name)
    with _PARSED_LOCK:
        _PARSED[key] = shader
    return shader


def _check_scale(mode: Mode, scale: float, frame: np.ndarray, opts: dict) -> int:
    height, width = frame.shape[:2]
    size = (opts or {}).get("size")
    for factor in (2, 4):
        if size:
            if int(size[0]) == width * factor and int(size[1]) == height * factor:
                return factor
        elif abs(float(scale) - factor) < 1e-3:
            return factor
    wanted = f"{size[0]}x{size[1]} from {width}x{height}" if size else repr(scale)
    raise AlgorithmError(f"{mode.algorithm_id} supports scales 2.0, 4.0, not {wanted}.")


def _prepare(frame: np.ndarray, algorithm_id: str) -> np.ndarray:
    array = np.asarray(frame, dtype=np.float32)
    if array.ndim != 3 or array.shape[2] != 4:
        raise AlgorithmError(f"{algorithm_id} expected HxWx4 frames, got {getattr(frame, 'shape', None)}")
    if array.shape[0] < 1 or array.shape[1] < 1:
        raise AlgorithmError(f"{algorithm_id} source size must be positive")
    return array


def run_chain(shaders: list[Shader], image, *, layers: list[dict] | None = None):
    """Clamp_Highlights around the shader chain, as upstream's mode presets order it."""
    caches = layers if layers is not None else [{} for _ in shaders]
    ceiling = highlight_ceiling(image)
    for shader, cache in zip(shaders, caches, strict=True):
        image = run_shader(shader, image, layers=cache)
    return clamp_highlights(image, ceiling)


def run_tiled(
    shaders: list[Shader], image, *, layers: list[dict] | None = None, tile: int = _TILE, pad: int = _TILE_PAD
):
    """``run_chain`` over overlapping source tiles, so a large still does not hold 56-lane maps whole.

    ``pad`` covers the chain's receptive field, so the kept centres match an untiled run.
    Returns a CPU tensor.
    """
    import torch

    _, _, height, width = image.shape
    if max(height, width) <= tile:
        return run_chain(shaders, image, layers=layers).cpu()
    output = None
    for y0 in range(0, height, tile):
        for x0 in range(0, width, tile):
            y1, x1 = min(y0 + tile, height), min(x0 + tile, width)
            py0, px0 = max(0, y0 - pad), max(0, x0 - pad)
            py1, px1 = min(height, y1 + pad), min(width, x1 + pad)
            part = run_chain(shaders, image[:, :, py0:py1, px0:px1], layers=layers).cpu()
            factor = part.shape[-1] // (px1 - px0)
            if output is None:
                output = torch.empty((1, part.shape[1], height * factor, width * factor), dtype=part.dtype)
            top, left = (y0 - py0) * factor, (x0 - px0) * factor
            output[:, :, y0 * factor : y1 * factor, x0 * factor : x1 * factor] = part[
                :, :, top : top + (y1 - y0) * factor, left : left + (x1 - x0) * factor
            ]
    return output


def upscale_frames(
    shaders: list[Shader], frames: list[np.ndarray], algorithm_id: str, device: str = "cpu"
) -> list[np.ndarray]:
    """Clamp_Highlights around the shader chain. Alpha is scaled nearest, as Real-ESRGAN does."""
    import torch
    import torch.nn.functional as F

    layers: list[dict] = [{} for _ in shaders]
    output: list[np.ndarray] = []
    with torch.no_grad():
        for frame in frames:
            array = _prepare(frame, algorithm_id)
            rgb = np.ascontiguousarray(array[:, :, :3].transpose(2, 0, 1))
            image = torch.from_numpy(rgb).unsqueeze(0).to(device)
            # MAIN is RGBA in mpv; the first layers' alpha column is zero, so its value is moot.
            image = torch.cat([image, torch.ones_like(image[:, :1])], dim=1)
            image = run_tiled(shaders, image, layers=layers).clamp(0.0, 1.0)
            color = image[0, :3].float().numpy().transpose(1, 2, 0)
            alpha = torch.from_numpy(np.ascontiguousarray(array[:, :, 3]))[None, None]
            alpha = F.interpolate(alpha, size=color.shape[:2], mode="nearest")[0, 0].numpy()
            output.append(np.dstack([color, alpha]).astype(np.float32, copy=False))
    return output


def _upscale(mode: Mode, frames: list[np.ndarray], scale: float, opts: dict) -> list[np.ndarray]:
    ok, reason = _availability(mode)
    if not ok:
        raise AlgorithmError(reason)
    if not frames:
        return []
    factor = _check_scale(mode, scale, _prepare(frames[0], mode.algorithm_id), opts)
    progress = job_progress(opts, len(frames))
    shaders = []
    for filename in files_for(mode, factor):
        try:
            path = resolve(filename, progress=progress)
        except WeightUnavailable as exc:
            raise AlgorithmError(f"{mode.algorithm_id}: {exc}") from exc
        shaders.append(load_shader(path))
    device, owner = _device(mode)
    try:
        return upscale_frames(shaders, frames, mode.algorithm_id, device)
    finally:
        if owner is not None:
            from middleware.src.comfy_matrix import gpu_lease

            gpu_lease.release(owner)


def _device(mode: Mode) -> tuple[str, str | None]:
    """CUDA under the shared lease when it admits us; the nets are small, so CPU otherwise."""
    import torch

    if not torch.cuda.is_available():
        return "cpu", None
    from middleware.src.comfy_matrix import try_admit

    owner = f"gif-upscale-{mode.algorithm_id}"
    if try_admit(owner, estimated_gb=0.5, kind="generate"):
        return "cpu", None
    return "cuda", owner


def _bind(mode: Mode) -> None:
    def available() -> tuple[bool, str]:
        return _availability(mode)

    def upscale(frames: list[np.ndarray], scale: float, opts: dict) -> list[np.ndarray]:
        return _upscale(mode, frames, scale, opts)

    register_algorithm(
        AlgorithmSpec(
            id=mode.algorithm_id,
            family="anime4k",
            content="anime",
            kind="neural",
            supports_scale=_SCALES,
            supports_downscale=False,
            needs_gpu=False,
            vram_mb_estimate=0,
            license="MIT",
            weights_sha256=sha_for(mode.upscale),
            available=available,
        ),
        upscale,
    )


for _mode in _MODES:
    _bind(_mode)
