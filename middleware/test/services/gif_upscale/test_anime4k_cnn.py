"""Anime4K v4 CNN modes parsed from the upstream GLSL (#1132).

Synthetic shaders cover the parser and the pass semantics offline. Tests that read the
real shaders skip when they are not in the GIF weight cache.
"""

from __future__ import annotations

import dataclasses
import hashlib
from pathlib import Path

import numpy as np
import pytest
import torch
import torch.nn.functional as F
from middleware.src.services.media.gif_upscale import policy, weights
from middleware.src.services.media.gif_upscale.base import AlgorithmError
from middleware.src.services.media.gif_upscale.neural import anime4k_cnn
from middleware.src.services.media.gif_upscale.neural.anime4k_cnn import (
    MODES,
    ConvPass,
    DepthToSpacePass,
    ShaderParseError,
    clamp_highlights,
    highlight_ceiling,
    parse_shader,
    run_shader,
)
from middleware.src.services.media.gif_upscale.registry import get_algorithm, list_algorithms
from middleware.src.services.media.gif_upscale.weights import WEIGHTS

_OFFSETS = [(x, y) for x in (-1.0, 0.0, 1.0) for y in (-1.0, 0.0, 1.0)]
_ANIME4K_FILES = sorted(name for name in WEIGHTS if name.startswith("Anime4K_"))


def _mat(values: dict[tuple[int, int], float] | None = None) -> str:
    """mat4 literal, column-major: entry (in, out) sits at index 4 * in + out."""
    flat = [0.0] * 16
    for (lane_in, lane_out), value in (values or {}).items():
        flat[4 * lane_in + lane_out] = value
    return "mat4(" + ", ".join(repr(value) for value in flat) + ")"


def _conv_pass(
    desc: str,
    bind: str,
    save: str,
    *,
    crelu: bool,
    terms: dict[tuple[str, float, float], dict[tuple[int, int], float]] | None = None,
    bias: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0),
    residual: bool = False,
) -> str:
    if crelu:
        defines = (
            f"#define go_0(x_off, y_off) (max(({bind}_texOff(vec2(x_off, y_off))), 0.0))\n"
            f"#define go_1(x_off, y_off) (max(-({bind}_texOff(vec2(x_off, y_off))), 0.0))\n"
        )
        macros = ("go_0", "go_1")
    else:
        defines = f"#define go_0(x_off, y_off) ({bind}_texOff(vec2(x_off, y_off)))\n"
        macros = ("go_0",)
    lines = []
    for macro in macros:
        for x_off, y_off in _OFFSETS:
            values = (terms or {}).get((macro, x_off, y_off))
            lead = "vec4 result = " if not lines else "result += "
            lines.append(f"    {lead}{_mat(values)} * {macro}({x_off}, {y_off});")
    tail = "result + MAIN_tex(MAIN_pos)" if residual else "result"
    return (
        f"//!DESC {desc}\n//!HOOK MAIN\n//!BIND {bind}\n//!SAVE {save}\n//!COMPONENTS 4\n"
        f"{defines}vec4 hook() {{\n" + "\n".join(lines) + f"\n    result += vec4{bias};\n    return {tail};\n}}\n"
    )


_DEPTH_TO_SPACE = """//!DESC Test-Depth-to-Space
//!HOOK MAIN
//!BIND MAIN
//!BIND conv2d_last_tf
//!SAVE MAIN
vec4 hook() {
    vec2 f0 = fract(conv2d_last_tf_pos * conv2d_last_tf_size);
    ivec2 i0 = ivec2(f0 * vec2(2.0));
    float c0 = conv2d_last_tf_tex((vec2(0.5) - f0) * conv2d_last_tf_pt + conv2d_last_tf_pos)[i0.y * 2 + i0.x];
    float c1 = c0;
    float c2 = c1;
    float c3 = c2;
    return vec4(c0, c1, c2, c3) + MAIN_tex(MAIN_pos);
}
"""


def _upscale_text(
    bias: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0),
    first_terms: dict | None = None,
) -> str:
    first = _conv_pass("Test-Conv-4x3x3x3", "MAIN", "conv2d_tf", crelu=False, terms=first_terms or _FIRST_TERMS)
    last = _conv_pass("Test-Conv-4x3x3x8", "conv2d_tf", "conv2d_last_tf", crelu=True, bias=bias, terms=_LAST_TERMS)
    return "// MIT License, synthetic\n" + first + last + _DEPTH_TO_SPACE


# Small but non-zero, so every input lane the DESC declares is live.
_FIRST_TERMS = {("go_0", x, y): {(i, o): 0.01 for i in range(3) for o in range(4)} for x, y in _OFFSETS}
_LAST_TERMS = {
    (m, x, y): {(i, o): 1e-7 for i in range(4) for o in range(4)} for m in ("go_0", "go_1") for x, y in _OFFSETS
}


def _image(rgb: np.ndarray) -> torch.Tensor:
    tensor = torch.from_numpy(np.ascontiguousarray(rgb.transpose(2, 0, 1), dtype=np.float32))[None]
    return torch.cat([tensor, torch.ones_like(tensor[:, :1])], dim=1)


def _isolate(monkeypatch, tmp_path: Path, mode: str) -> Path:
    cache = tmp_path / "cache"
    monkeypatch.setenv("IMAGE_TOOLKIT_GIF_UPSCALE_WEIGHTS_POLICY", mode)
    monkeypatch.setenv("IMAGE_TOOLKIT_GIF_UPSCALE_CACHE", str(cache))
    monkeypatch.setattr(weights, "hub_root", lambda: tmp_path / "hub")
    return cache


def _real_cache() -> Path:
    root = policy.cache_dir()
    if not all((root / name).is_file() for name in _ANIME4K_FILES):
        pytest.skip("Anime4K GLSL shaders are not cached")
    return root


# --- parser ----------------------------------------------------------------------


def test_mat4_is_column_major_and_offsets_are_x_then_y() -> None:
    terms = {("go_0", x, y): {(i, o): 0.001 for i in range(3) for o in range(4)} for x, y in _OFFSETS}
    terms[("go_0", 1.0, -1.0)] = {(i, o): 0.001 for i in range(3) for o in range(4)} | {(2, 1): 0.5}
    shader = parse_shader(_conv_pass("Test-Conv-4x3x3x3", "MAIN", "conv2d_tf", crelu=False, terms=terms), "t")
    (step,) = shader.passes
    # in lane 2 -> out lane 1, x_off=+1 (column 2), y_off=-1 (row 0).
    assert step.weight[1, 2, 0, 2] == pytest.approx(0.5)
    assert step.weight[2, 1, 0, 2] == pytest.approx(0.001)
    assert step.weight.shape == (4, 4, 3, 3)
    assert not step.weight[:, 3].any()  # the alpha lane GLSL pads to vec4
    assert step.effective_shape() == step.declared_shape() == (4, 3, 3, 3)


def test_crelu_macros_and_depth_to_space_parse() -> None:
    shader = parse_shader(_upscale_text(), "t")
    first, last, shuffle = shader.passes
    assert isinstance(first, ConvPass) and first.inputs == (("MAIN", 0),)
    assert isinstance(last, ConvPass) and last.inputs == (("conv2d_tf", 1), ("conv2d_tf", -1))
    assert last.weight.shape == (4, 8, 3, 3)
    assert isinstance(shuffle, DepthToSpacePass) and shuffle.sources == ("conv2d_last_tf",) * 4


def test_shape_that_disagrees_with_desc_is_refused() -> None:
    text = _conv_pass("Test-Conv-4x3x3x8", "MAIN", "conv2d_tf", crelu=False, terms=_FIRST_TERMS)
    with pytest.raises(ShaderParseError, match="declared"):
        parse_shader(text, "t")


def test_missing_kernel_tap_is_refused() -> None:
    text = _conv_pass("Test-Conv-4x3x3x3", "MAIN", "conv2d_tf", crelu=False, terms=_FIRST_TERMS)
    dropped = "\n".join(line for line in text.splitlines() if "go_0(1.0, 1.0)" not in line)
    with pytest.raises(ShaderParseError, match="terms"):
        parse_shader(dropped, "t")


# --- pass semantics ----------------------------------------------------------------


def test_depth_to_space_lane_order_matches_glsl() -> None:
    # Lane i0.y * 2 + i0.x lands at (2y + i0.y, 2x + i0.x).
    shader = parse_shader(_upscale_text(bias=(0.1, 0.2, 0.3, 0.4)), "t")
    out = run_shader(shader, torch.zeros((1, 4, 3, 3)))
    residual = out[0, 0].numpy()
    assert out.shape == (1, 4, 6, 6)
    np.testing.assert_allclose(residual[0::2, 0::2], 0.1, atol=1e-5)
    np.testing.assert_allclose(residual[0::2, 1::2], 0.2, atol=1e-5)
    np.testing.assert_allclose(residual[1::2, 0::2], 0.3, atol=1e-5)
    np.testing.assert_allclose(residual[1::2, 1::2], 0.4, atol=1e-5)


def test_zero_residual_upscale_is_bilinear_and_keeps_a_constant() -> None:
    shader = parse_shader(_upscale_text(), "t")
    rng = np.random.default_rng(3)
    image = _image(rng.random((5, 7, 3), dtype=np.float32))
    out = run_shader(shader, image)
    expected = F.interpolate(image, scale_factor=2, mode="bilinear", align_corners=False)
    torch.testing.assert_close(out, expected, atol=1e-4, rtol=0)
    flat = run_shader(shader, _image(np.full((4, 4, 3), 0.4, dtype=np.float32)))
    torch.testing.assert_close(flat[:, :3], torch.full((1, 3, 8, 8), 0.4), atol=1e-4, rtol=0)


def test_border_taps_clamp_like_texoff() -> None:
    # Only the x_off=-1 tap is live, so column 0 must read itself, not zero padding.
    terms = {("go_0", x, y): {(i, o): 1e-6 for i in range(3) for o in range(4)} for x, y in _OFFSETS}
    terms[("go_0", -1.0, 0.0)] = {(i, o): 1e-6 for i in range(3) for o in range(4)} | {(0, 0): 1.0}
    shader = parse_shader(_conv_pass("Test-Conv-4x3x3x3", "MAIN", "conv2d_tf", crelu=False, terms=terms), "t")
    image = _image(np.tile(np.arange(1, 5, dtype=np.float32)[None, :, None], (2, 1, 3)))
    assert run_shader(shader, image) is image  # SAVE conv2d_tf leaves MAIN alone
    step = shader.passes[0]
    padded = F.pad(image, (1, 1, 1, 1), mode="replicate")
    lane0 = F.conv2d(padded, torch.from_numpy(step.weight), torch.from_numpy(step.bias))[0, 0, 0].numpy()
    np.testing.assert_allclose(lane0, [1.0, 1.0, 2.0, 3.0], atol=1e-3)


def test_clamp_highlights_caps_luma_at_the_source_neighbourhood_max() -> None:
    source = _image(np.full((6, 6, 3), 0.5, dtype=np.float32))
    ceiling = highlight_ceiling(source)
    overshoot = source.clone()
    overshoot[:, :3, 2, 2] = 0.9
    clamped = clamp_highlights(overshoot, ceiling)
    torch.testing.assert_close(clamped[:, :3], source[:, :3], atol=1e-6, rtol=0)
    darker = source.clone()
    darker[:, :3, 1, 1] = 0.2
    torch.testing.assert_close(clamp_highlights(darker, ceiling), darker)


# --- registration and weights ------------------------------------------------------


def test_modes_register_with_pinned_shaders() -> None:
    rows = {row["id"]: row for row in list_algorithms()}
    assert "anime4k" in rows  # the v1 push stays
    for mode in MODES.values():
        row = rows[mode.algorithm_id]
        assert row["family"] == "anime4k"
        assert row["content"] == "anime"
        assert row["supports_scale"] == [2.0, 4.0]
        assert row["supports_downscale"] is False
        assert row["needs_gpu"] is False
        assert row["license"] == "MIT"
        assert row["weights_sha256"] == WEIGHTS[mode.upscale].sha256
        for filename in (mode.restore, mode.upscale, mode.second):
            assert filename in WEIGHTS


def test_offline_without_shaders_names_the_missing_files(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "offline")
    mode = MODES["anime4k-mode-a"]
    ok, reason = get_algorithm(mode.algorithm_id).spec.available()
    assert not ok
    assert reason == (
        "anime4k-mode-a shaders are not cached (Anime4K_Restore_CNN_M.glsl, "
        "Anime4K_Upscale_CNN_x2_M.glsl, Anime4K_Upscale_CNN_x2_S.glsl) and gif_upscale.weights_policy is offline."
    )
    frame = np.ones((4, 4, 4), dtype=np.float32)
    with pytest.raises(AlgorithmError, match="weights_policy is offline"):
        get_algorithm(mode.algorithm_id).upscale([frame], 2.0, {"size": (8, 8)})


def test_on_demand_fetches_through_ensure_weight_and_parses(tmp_path, monkeypatch) -> None:
    cache = _isolate(monkeypatch, tmp_path, "on_demand")
    payload = _upscale_text().encode()
    mode = MODES["anime4k-mode-a"]
    for filename in (mode.restore, mode.upscale, mode.second):
        entry = dataclasses.replace(WEIGHTS[filename], sha256=hashlib.sha256(payload).hexdigest(), size=len(payload))
        monkeypatch.setitem(WEIGHTS, filename, entry)
    fetched: list[str] = []

    def download(url: str, destination: Path, _progress=None) -> None:
        fetched.append(url.rsplit("/", 1)[1])
        destination.write_bytes(payload)

    monkeypatch.setattr(policy, "_download", download)
    ok, note = get_algorithm(mode.algorithm_id).spec.available()
    assert ok and "download on first use" in note
    # A synthetic x2 shader stands in for the restore pass too, so 2x here is 4x overall.
    frame = np.dstack([np.full((3, 5, 3), 0.25, dtype=np.float32), np.ones((3, 5), dtype=np.float32)])
    frame[0, 0, 3] = 0.0
    (out,) = get_algorithm(mode.algorithm_id).upscale([frame], 2.0, {"size": (10, 6)})
    assert fetched == [mode.restore, mode.upscale]
    assert sorted(path.name for path in cache.iterdir()) == sorted(fetched)
    assert out.shape == (12, 20, 4)
    np.testing.assert_allclose(out[..., :3], 0.25, atol=1e-3)
    assert out[0:4, 0:4, 3].max() == 0.0 and out[4:, 4:, 3].min() == 1.0


def test_unsupported_scale_is_refused(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "on_demand")
    monkeypatch.setattr(anime4k_cnn, "is_cached", lambda _name: True)
    frame = np.ones((4, 4, 4), dtype=np.float32)
    with pytest.raises(AlgorithmError, match="supports scales 2.0, 4.0"):
        get_algorithm("anime4k-mode-a").upscale([frame], 3.0, {"size": (12, 12)})


def test_shader_table_rows_are_pinned_to_the_v4_tag() -> None:
    assert len(_ANIME4K_FILES) == 8
    for name in _ANIME4K_FILES:
        entry = WEIGHTS[name]
        assert entry.url.startswith(
            "https://raw.githubusercontent.com/bloc97/Anime4K/4029bf701ecaa15f163cdc49cffe5501c1acf410/glsl/"
        )
        assert entry.url.endswith("/" + name)
        assert 10_000 < entry.size < 1_000_000


# --- real shaders (skip when not cached) ---------------------------------------------


def test_real_shaders_parse_to_their_declared_shapes() -> None:
    root = _real_cache()
    passes = {}
    for name in _ANIME4K_FILES:
        shader = anime4k_cnn.load_shader(root / name)
        passes[name] = len(shader.passes)
        for step in shader.passes:
            if isinstance(step, ConvPass):
                assert step.effective_shape() == step.declared_shape(), (name, step.desc)
        is_upscale = "Upscale" in name
        assert isinstance(shader.passes[-1], DepthToSpacePass) is is_upscale
    assert passes["Anime4K_Restore_CNN_S.glsl"] == 4
    assert passes["Anime4K_Restore_CNN_M.glsl"] == 8
    assert passes["Anime4K_Restore_CNN_L.glsl"] == 9
    assert passes["Anime4K_Upscale_CNN_x2_S.glsl"] == 5
    assert passes["Anime4K_Upscale_CNN_x2_M.glsl"] == 9
    assert passes["Anime4K_Upscale_CNN_x2_L.glsl"] == 10


@pytest.mark.parametrize("algorithm_id", sorted(MODES))
def test_real_modes_scale_exactly_and_deterministically(algorithm_id: str) -> None:
    _real_cache()
    rng = np.random.default_rng(11)
    frame = np.dstack([rng.random((8, 8, 3), dtype=np.float32), np.ones((8, 8), dtype=np.float32)])
    upscale = get_algorithm(algorithm_id).upscale
    first = upscale([frame], 2.0, {"size": (16, 16)})[0]
    again = upscale([frame], 2.0, {"size": (16, 16)})[0]
    assert first.shape == (16, 16, 4)
    np.testing.assert_array_equal(first, again)
    assert upscale([frame], 4.0, {"size": (32, 32)})[0].shape == (32, 32, 4)
    flat = np.dstack([np.full((8, 8, 3), 0.5, dtype=np.float32), np.ones((8, 8), dtype=np.float32)])
    out = upscale([flat], 2.0, {"size": (16, 16)})[0]
    # The trained residual leaves well under a code of ripple; the clamp caps luma, not channels.
    assert np.abs(out[..., :3] - 0.5).max() < 1 / 255
    luma = out[..., :3] @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    assert luma.max() <= 0.5 + 1e-5


def test_real_upscale_beats_bilinear_on_line_art() -> None:
    # Pins the kernel orientation: transposed or flipped taps lose to bilinear here.
    root = _real_cache()
    shader = anime4k_cnn.load_shader(root / "Anime4K_Upscale_CNN_x2_M.glsl")
    yy, xx = np.mgrid[0:256, 0:256].astype(np.float32)
    ink = (np.abs(np.hypot(xx - 128, yy - 128) - 70) < 3) | (np.abs(xx - 0.4 * yy - 40) < 2.5)
    fine = np.where(ink[..., None], 0.1, np.array([0.95, 0.8, 0.6], dtype=np.float32)).astype(np.float32)
    truth = fine.reshape(64, 4, 64, 4, 3).mean(axis=(1, 3))
    low = truth.reshape(32, 2, 32, 2, 3).mean(axis=(1, 3))
    image = _image(low)
    with torch.no_grad():
        cnn = run_shader(shader, image)[0, :3].clamp(0, 1).numpy().transpose(1, 2, 0)
    bilinear = F.interpolate(image, scale_factor=2, mode="bilinear", align_corners=False)[0, :3]
    bilinear = bilinear.numpy().transpose(1, 2, 0)
    assert np.mean((cnn - truth) ** 2) < 0.9 * np.mean((bilinear - truth) ** 2)


def test_tiled_run_matches_whole_frame() -> None:
    root = _real_cache()
    mode = MODES["anime4k-mode-a"]
    shaders = [anime4k_cnn.load_shader(root / name) for name in anime4k_cnn.files_for(mode, 4)]
    rng = np.random.default_rng(5)
    image = _image(rng.random((37, 29, 3), dtype=np.float32))
    with torch.no_grad():
        whole = anime4k_cnn.run_chain(shaders, image)
        tiled = anime4k_cnn.run_tiled(shaders, image, tile=12)
    assert tiled.shape == (1, 4, 148, 116)
    torch.testing.assert_close(tiled, whole, atol=1e-5, rtol=0)


def test_gif_resample_through_mode_a(tmp_path) -> None:
    _real_cache()
    from middleware.src.services.media.subtabs import resample
    from PIL import Image

    source = tmp_path / "in.gif"
    output = tmp_path / "out.gif"
    frames = [Image.new("RGB", (12, 8), color) for color in ((200, 40, 40), (40, 40, 200))]
    frames[0].save(source, format="GIF", save_all=True, append_images=frames[1:], duration=50, loop=0)
    params = {"input_path": str(source), "output_path": str(output), "factor": 2, "algorithm": "anime4k-mode-a"}
    result = resample(params)
    assert result["success"] is True, result
    with Image.open(output) as written:
        assert written.size == (24, 16)
        assert written.n_frames == 2


def test_cuda_runs_under_the_lease_and_falls_back_to_cpu(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "on_demand")
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    released: list[str] = []
    monkeypatch.setattr("middleware.src.comfy_matrix.gpu_lease.release", released.append)
    mode = MODES["anime4k-mode-a"]

    monkeypatch.setattr("middleware.src.comfy_matrix.try_admit", lambda *_a, **_k: "GPU busy")
    assert anime4k_cnn._device(mode) == ("cpu", None)

    monkeypatch.setattr("middleware.src.comfy_matrix.try_admit", lambda *_a, **_k: None)
    assert anime4k_cnn._device(mode) == ("cuda", "gif-upscale-anime4k-mode-a")

    devices: list[str] = []

    def boom(_shaders, _frames, _algorithm_id, device="cpu"):
        devices.append(device)
        raise RuntimeError("CUDA out of memory")

    monkeypatch.setattr(anime4k_cnn, "is_cached", lambda _name: True)
    monkeypatch.setattr(anime4k_cnn, "resolve", lambda name, **_k: Path(name))
    monkeypatch.setattr(anime4k_cnn, "load_shader", lambda path: path)
    monkeypatch.setattr(anime4k_cnn, "upscale_frames", boom)
    frame = np.ones((4, 4, 4), dtype=np.float32)
    with pytest.raises(RuntimeError):
        get_algorithm(mode.algorithm_id).upscale([frame], 2.0, {"size": (8, 8)})
    assert devices == ["cuda"]
    assert released == ["gif-upscale-anime4k-mode-a"]
