"""waifu2x UpConv7 and CUNet (#1135): rows, JSON loader, padding, tiling, denoise, GIF path.

Offline except the last tests, which use the real pinned files only when they are cached.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
import torch
import torch.nn as nn
from middleware.src.services.media.gif_upscale.base import AlgorithmError
from middleware.src.services.media.gif_upscale.neural import waifu2x
from middleware.src.services.media.gif_upscale.neural.waifu2x import (
    UpConv7,
    UpCUNet,
    forward_2x,
    load_json_state,
)
from middleware.src.services.media.gif_upscale.registry import get_algorithm, list_algorithms
from middleware.src.services.media.gif_upscale.tiling import process_tiled
from middleware.src.services.media.gif_upscale.weights import WEIGHTS
from PIL import Image, ImageDraw

_UPCONV = "waifu2x-upconv7-2x"
_CUNET = "waifu2x-cunet-2x"
_FILES = {
    _UPCONV: "waifu2x_upconv_7_art_scale2.0x_model.json",
    _CUNET: "waifu2x_cunet_art_scale2.0x_model.json",
}


def _isolate(monkeypatch, cache: Path, policy: str) -> Path:
    monkeypatch.setenv("IMAGE_TOOLKIT_GIF_UPSCALE_WEIGHTS_POLICY", policy)
    monkeypatch.setenv("IMAGE_TOOLKIT_GIF_UPSCALE_CACHE", str(cache))
    monkeypatch.setattr("middleware.src.services.media.gif_upscale.weights.hub_root", lambda: cache / "no-hub")
    return cache


def _no_lease(monkeypatch) -> None:
    monkeypatch.setattr("middleware.src.comfy_matrix.try_admit", lambda *_a, **_k: None)
    monkeypatch.setattr("middleware.src.comfy_matrix.gpu_lease.release", lambda *_a, **_k: None)


def _export(model: nn.Module) -> bytes:
    """The waifu2x JSON layout: one entry per convolution, in definition order."""
    layers = []
    for module in model.modules():
        if isinstance(module, (nn.Conv2d, nn.ConvTranspose2d)):
            full = isinstance(module, nn.ConvTranspose2d)
            layers.append(
                {
                    "class_name": "nn.SpatialFullConvolution" if full else "nn.SpatialConvolutionMM",
                    "dW": module.stride[1],
                    "dH": module.stride[0],
                    "padW": module.padding[1],
                    "padH": module.padding[0],
                    "weight": module.weight.detach().tolist(),
                    "bias": module.bias.detach().tolist(),
                }
            )
    return json.dumps(layers).encode()


def _pin(monkeypatch, filename: str, payload: bytes) -> None:
    entry = dataclasses.replace(WEIGHTS[filename], sha256=hashlib.sha256(payload).hexdigest(), size=len(payload))
    monkeypatch.setitem(WEIGHTS, filename, entry)


def test_rows_offline_name_the_file(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "offline")
    rows = {row["id"]: row for row in list_algorithms()}
    for algorithm_id, filename in _FILES.items():
        row = rows[algorithm_id]
        assert row["available"] is False
        assert filename in row["reason"] and "offline" in row["reason"]
        assert row["family"] == "waifu2x"
        assert row["content"] == "anime"
        assert row["kind"] == "neural"
        assert row["supports_scale"] == [2.0]
        assert row["supports_downscale"] is False
        assert row["license"] == "MIT"
        assert row["weights_sha256"] == WEIGHTS[filename].sha256


def test_on_demand_rows_are_available_without_fetching(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "on_demand")

    def boom(*_args, **_kwargs):
        raise AssertionError("listing downloaded a weight")

    monkeypatch.setattr("middleware.src.services.media.gif_upscale.policy._download", boom)
    rows = {row["id"]: row for row in list_algorithms()}
    for algorithm_id, filename in _FILES.items():
        assert rows[algorithm_id]["available"] is True
        assert filename in rows[algorithm_id]["note"]
        assert "downloads on first use" in rows[algorithm_id]["note"]
    assert list(tmp_path.iterdir()) == []


def test_table_pins_every_level_at_a_commit() -> None:
    for arch in ("upconv_7", "cunet"):
        for level in ("", "noise0_", "noise1_", "noise2_", "noise3_"):
            entry = WEIGHTS[f"waifu2x_{arch}_art_{level}scale2.0x_model.json"]
            assert entry.url == (
                "https://raw.githubusercontent.com/nagadomi/waifu2x/"
                f"cc385f97a9debfe611316aabfd5d8bb30ba2dbeb/models/{arch}/art/{level}scale2.0x_model.json"
            )
            assert entry.size > 1_000_000


@pytest.mark.parametrize("cls", [UpConv7, UpCUNet])
@pytest.mark.parametrize("size", [(1, 1), (1, 7), (3, 5), (41, 43)])
def test_forward_2x_any_size(cls, size) -> None:
    torch.manual_seed(0)
    model = cls().eval()
    with torch.no_grad():
        out = forward_2x(model, torch.rand(1, 3, *size))
    assert out.shape == (1, 3, size[0] * 2, size[1] * 2)
    assert torch.isfinite(out).all()
    assert float(out.min()) >= 0.0 and float(out.max()) <= 1.0


@pytest.mark.parametrize("cls", [UpConv7, UpCUNet])
def test_json_loader_round_trip(cls, tmp_path) -> None:
    torch.manual_seed(1)
    source = cls()
    path = tmp_path / "model.json"
    path.write_bytes(_export(source))
    target = cls()
    loaded = target.load_state_dict(load_json_state(target, path), strict=True)
    assert loaded.missing_keys == [] and loaded.unexpected_keys == []
    for name, tensor in source.state_dict().items():
        assert torch.equal(target.state_dict()[name], tensor), name


def test_json_loader_names_a_mismatched_layer(tmp_path) -> None:
    layers = json.loads(_export(UpConv7()))
    layers[3]["weight"] = [[[[0.0]]]]
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(layers))
    with pytest.raises(AlgorithmError, match="layer 3 weight"):
        load_json_state(UpConv7(), path)
    path.write_text(json.dumps(layers[:-1]))
    with pytest.raises(AlgorithmError, match="6 layers; the network has 7"):
        load_json_state(UpConv7(), path)
    layers = json.loads(_export(UpConv7()))
    layers[6]["class_name"] = "nn.SpatialConvolutionMM"
    path.write_text(json.dumps(layers))
    with pytest.raises(AlgorithmError, match="layer 6 is nn.SpatialConvolutionMM"):
        load_json_state(UpConv7(), path)


def _run(model: nn.Module):
    def run(tile: np.ndarray) -> np.ndarray:
        tensor = torch.from_numpy(np.ascontiguousarray(tile.transpose(2, 0, 1))).unsqueeze(0)
        return forward_2x(model, tensor)[0].numpy().transpose(1, 2, 0)

    return run


def test_upconv7_tiled_matches_untiled() -> None:
    torch.manual_seed(2)
    model = UpConv7().eval()
    spec = waifu2x.MODELS[0]
    frame = np.random.default_rng(0).random((90, 101, 3)).astype(np.float32)
    with torch.no_grad():
        whole = _run(model)(frame)
        tiled = process_tiled(frame, _run(model), scale=2, tile=64, overlap=spec.overlap)
    assert tiled.shape == whole.shape == (180, 202, 3)
    assert np.allclose(tiled, whole, atol=1e-5)


def test_cunet_tiled_is_close_to_untiled() -> None:
    torch.manual_seed(3)
    model = UpCUNet().eval()
    spec = waifu2x.MODELS[1]
    frame = np.random.default_rng(1).random((70, 75, 3)).astype(np.float32)
    with torch.no_grad():
        whole = _run(model)(frame)
        tiled = process_tiled(frame, _run(model), scale=2, tile=40, overlap=spec.overlap)
    assert tiled.shape == whole.shape == (140, 150, 3)
    assert np.isfinite(tiled).all()
    # SE pooling sees a different tile, so only a loose bound holds.
    assert float(np.abs(tiled - whole).mean()) < 0.05


@pytest.mark.parametrize(
    ("raw", "level"), [(None, None), (-1, None), ("-1", None), ("", None), (0, 0), (3, 3), ("2", 2), (1.0, 1)]
)
def test_denoise_levels(raw, level) -> None:
    assert waifu2x._denoise({"params": {"denoise": raw}}) == level


@pytest.mark.parametrize("raw", [4, -2, 1.5, "high", True])
def test_denoise_rejects_other_values(raw) -> None:
    with pytest.raises(AlgorithmError, match="denoise"):
        waifu2x._denoise({"params": {"denoise": raw}})


def test_offline_missing_noise_level_names_that_file(tmp_path, monkeypatch) -> None:
    cache = _isolate(monkeypatch, tmp_path, "offline")
    payload = _export(UpConv7())
    (cache / _FILES[_UPCONV]).write_bytes(payload)
    _pin(monkeypatch, _FILES[_UPCONV], payload)
    assert get_algorithm(_UPCONV).spec.available() == (True, "")
    frame = np.zeros((3, 3, 4), dtype=np.float32)
    with pytest.raises(AlgorithmError, match="waifu2x_upconv_7_art_noise2_scale2.0x_model.json"):
        get_algorithm(_UPCONV).upscale([frame], 2.0, {"params": {"denoise": 2}})


def test_rejects_other_scales(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "on_demand")
    with pytest.raises(AlgorithmError, match="scale 2.0"):
        get_algorithm(_CUNET).upscale([np.zeros((2, 2, 4), dtype=np.float32)], 4.0, {})


def test_denoise_picks_its_file_and_takes_a_lease(tmp_path, monkeypatch) -> None:
    cache = _isolate(monkeypatch, tmp_path, "on_demand")
    filename = "waifu2x_upconv_7_art_noise1_scale2.0x_model.json"
    payload = _export(UpConv7())
    _pin(monkeypatch, filename, payload)
    fetched: list[str] = []

    def download(url, destination, _progress=None):
        fetched.append(url)
        destination.write_bytes(payload)

    monkeypatch.setattr("middleware.src.services.media.gif_upscale.policy._download", download)
    leases: list[str] = []
    monkeypatch.setattr("middleware.src.comfy_matrix.try_admit", lambda owner, **_k: leases.append(owner))
    monkeypatch.setattr("middleware.src.comfy_matrix.gpu_lease.release", lambda owner: leases.append(f"-{owner}"))
    frame = np.random.default_rng(2).random((5, 3, 4)).astype(np.float32)
    out = get_algorithm(_UPCONV).upscale([frame], 2.0, {"params": {"denoise": 1}})
    assert fetched == [WEIGHTS[filename].url]
    assert (cache / filename).is_file()
    assert out[0].shape == (10, 6, 4)
    assert leases == [f"gif-upscale-{_UPCONV}", f"-gif-upscale-{_UPCONV}"]


def _gif(path: Path, sizes: tuple[int, int], frames: int) -> None:
    width, height = sizes
    images = []
    for index in range(frames):
        image = Image.new("P", (width, height), 0)
        image.putpalette([0, 0, 0, 200, 40, 40, 40, 200, 40, 40, 40, 200] + [0] * (256 - 4) * 3)
        for y in range(height):
            for x in range(width):
                image.putpixel((x, y), 0 if (x == 0 and y == 0) else 1 + (x + y + index) % 3)
        images.append(image)
    durations = [30, 70, 120][:frames]
    images[0].save(
        path,
        save_all=True,
        append_images=images[1:],
        duration=durations if frames > 1 else durations[0],
        loop=3,
        transparency=0,
        disposal=[2, 1, 2][:frames] if frames > 1 else 2,
    )


@pytest.mark.parametrize(("sizes", "frames", "denoise"), [((5, 3), 3, 1), ((7, 1), 1, None)])
def test_resample_gif_through_upconv7(tmp_path, monkeypatch, sizes, frames, denoise) -> None:
    from middleware.src.services.media.gif_upscale.pipeline import resample_gif

    _isolate(monkeypatch, tmp_path, "on_demand")
    _no_lease(monkeypatch)
    level = "" if denoise is None else f"noise{denoise}_"
    filename = f"waifu2x_upconv_7_art_{level}scale2.0x_model.json"
    payload = _export(UpConv7())
    _pin(monkeypatch, filename, payload)
    fetched: list[str] = []

    def download(url, destination, _progress=None):
        fetched.append(url)
        destination.write_bytes(payload)

    monkeypatch.setattr("middleware.src.services.media.gif_upscale.policy._download", download)
    source = tmp_path / "in.gif"
    output = tmp_path / "out.gif"
    _gif(source, sizes, frames)
    params = {"mode": "factor", "factor": 2, "algorithm": _UPCONV, "denoise": denoise}
    result = resample_gif(str(source), str(output), params)
    assert result["success"] is True, result
    assert fetched == [WEIGHTS[filename].url]
    with Image.open(output) as gif:
        assert gif.size == (sizes[0] * 2, sizes[1] * 2)
        assert getattr(gif, "n_frames", 1) == frames
        if frames > 1:
            assert gif.info.get("loop") == 3
        durations = []
        for index in range(frames):
            gif.seek(index)
            durations.append(gif.info.get("duration"))
            rgba = gif.convert("RGBA")
            assert rgba.getpixel((0, 0))[3] == 0
            assert rgba.getpixel((1, 1))[3] == 0
            assert rgba.getpixel((2, 0))[3] == 255
            assert rgba.getpixel((sizes[0] * 2 - 1, sizes[1] * 2 - 1))[3] == 255
    assert durations == [30, 70, 120][:frames]


def _cached(filename: str) -> Path:
    path = Path.home() / ".cache" / "image-toolkit" / "gif-upscale" / filename
    if not path.is_file():
        pytest.skip(f"{filename} is not cached")
    return path


def _psnr(a: np.ndarray, b: np.ndarray) -> float:
    return float(10 * np.log10(1.0 / np.mean((a - b) ** 2)))


@pytest.mark.parametrize("algorithm_id", [_UPCONV, _CUNET])
def test_real_weights_beat_bicubic(algorithm_id) -> None:
    """A miswired graph loads cleanly but cannot beat bicubic on flat art with hard edges."""
    path = _cached(_FILES[algorithm_id])
    assert hashlib.sha256(path.read_bytes()).hexdigest() == WEIGHTS[_FILES[algorithm_id]].sha256
    model = UpConv7() if algorithm_id == _UPCONV else UpCUNet()
    model.load_state_dict(load_json_state(model, path), strict=True)
    art = Image.new("RGB", (96, 96), (240, 220, 200))
    draw = ImageDraw.Draw(art)
    draw.ellipse((10, 10, 70, 70), fill=(200, 40, 60), outline=(20, 20, 20), width=3)
    draw.rectangle((50, 40, 90, 85), fill=(40, 90, 200), outline=(10, 10, 10), width=2)
    draw.line((0, 90, 95, 5), fill=(0, 0, 0), width=2)
    small = art.resize((48, 48), Image.Resampling.BICUBIC)
    truth = np.asarray(art, dtype=np.float32) / 255.0
    bicubic = np.asarray(small.resize((96, 96), Image.Resampling.BICUBIC), dtype=np.float32) / 255.0
    with torch.no_grad():
        out = _run(model.eval())(np.asarray(small, dtype=np.float32) / 255.0)
    assert _psnr(out, truth) > _psnr(bicubic, truth) + 3.0
