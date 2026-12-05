"""Real-CUGAN rows, port parity with spandrel's layout, global-SE tiling, and the GIF path (#1134).

Offline: weights are random state dicts in tmp. The real-file test skips when not cached.
"""

from __future__ import annotations

import dataclasses
import hashlib
import re
from pathlib import Path

import numpy as np
import pytest
import torch
from middleware.src.services.media.gif_upscale import weights
from middleware.src.services.media.gif_upscale.base import AlgorithmError
from middleware.src.services.media.gif_upscale.licenses import LICENSES
from middleware.src.services.media.gif_upscale.neural import realcugan
from middleware.src.services.media.gif_upscale.neural.realcugan import (
    UpCunet2x,
    UpCunet3x,
    UpCunet4x,
    forward_tiled,
)
from middleware.src.services.media.gif_upscale.registry import get_algorithm, list_algorithms
from middleware.src.services.media.gif_upscale.weights import WEIGHTS
from PIL import Image

_IDS = {
    "realcugan-2x": "up2x-latest-conservative.pth",
    "realcugan-2x-no-denoise": "up2x-latest-no-denoise.pth",
    "realcugan-2x-denoise1x": "up2x-latest-denoise1x.pth",
    "realcugan-2x-denoise2x": "up2x-latest-denoise2x.pth",
    "realcugan-2x-denoise3x": "up2x-latest-denoise3x.pth",
    "realcugan-3x": "up3x-latest-conservative.pth",
    "realcugan-3x-no-denoise": "up3x-latest-no-denoise.pth",
    "realcugan-3x-denoise3x": "up3x-latest-denoise3x.pth",
    "realcugan-4x": "up4x-latest-conservative.pth",
    "realcugan-4x-no-denoise": "up4x-latest-no-denoise.pth",
    "realcugan-4x-denoise3x": "up4x-latest-denoise3x.pth",
}
_NETS = {2: UpCunet2x, 3: UpCunet3x, 4: UpCunet4x}


def _isolate(monkeypatch, tmp_path: Path, policy: str) -> Path:
    cache = tmp_path / "cache"
    monkeypatch.setenv("IMAGE_TOOLKIT_GIF_UPSCALE_WEIGHTS_POLICY", policy)
    monkeypatch.setenv("IMAGE_TOOLKIT_GIF_UPSCALE_CACHE", str(cache))
    monkeypatch.setattr(weights, "hub_root", lambda: tmp_path / "hub")
    return cache


def _net(scale: int, seed: int = 0) -> torch.nn.Module:
    torch.manual_seed(seed)
    return _NETS[scale]().eval()


def test_every_level_is_listed_and_offline_reason_names_the_file(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "offline")
    rows = {row["id"]: row for row in list_algorithms()}
    assert {key for key in rows if key.startswith("realcugan")} == set(_IDS)
    for algorithm_id, filename in _IDS.items():
        row = rows[algorithm_id]
        scale = float(filename[2])
        assert row["available"] is False
        assert filename in row["reason"] and "offline" in row["reason"]
        assert row["supports_scale"] == [scale]
        assert row["family"] == "real-cugan"
        assert row["content"] == "anime"
        assert row["kind"] == "neural"
        assert row["needs_gpu"] is True
        assert row["supports_downscale"] is False
        assert row["license"] == LICENSES["real-cugan"].spdx == "MIT"
        assert row["weights_sha256"] == WEIGHTS[filename].sha256
        assert row["vram_mb_estimate"] >= 1000


def test_on_demand_listing_marks_rows_available_without_fetching(tmp_path, monkeypatch) -> None:
    cache = _isolate(monkeypatch, tmp_path, "on_demand")

    def boom(*_args, **_kwargs):
        raise AssertionError("listing downloaded a weight")

    monkeypatch.setattr("middleware.src.services.media.gif_upscale.policy._download", boom)
    rows = {row["id"]: row for row in list_algorithms()}
    for algorithm_id, filename in _IDS.items():
        assert rows[algorithm_id]["available"] is True
        assert filename in rows[algorithm_id]["note"]
    assert not cache.exists()


def test_bad_policy_is_the_reason(monkeypatch) -> None:
    monkeypatch.setenv("IMAGE_TOOLKIT_GIF_UPSCALE_WEIGHTS_POLICY", "sometimes")
    ok, reason = get_algorithm("realcugan-2x").spec.available()
    assert ok is False
    assert "weights_policy" in reason


def test_table_pins_all_eleven_files_to_one_commit() -> None:
    pinned = {name: entry for name, entry in WEIGHTS.items() if name.startswith("up")}
    assert set(pinned) == set(_IDS.values())
    for entry in pinned.values():
        assert re.fullmatch(
            r"https://raw\.githubusercontent\.com/wuzerun-888/Real-CUGAN/[0-9a-f]{40}/weights_v3/"
            + re.escape(entry.filename),
            entry.url,
        )
        assert re.fullmatch(r"[0-9a-f]{64}", entry.sha256)
        assert 5_000_000 < entry.size < 6_000_000


@pytest.mark.parametrize("scale", [2, 3, 4])
def test_port_matches_spandrel_layout_and_output(scale) -> None:
    arch = pytest.importorskip("spandrel.architectures.RealCUGAN")
    torch.manual_seed(scale)
    reference = getattr(arch, f"UpCunet{scale}x")().eval()
    port = _NETS[scale]().eval()
    result = port.load_state_dict(reference.state_dict(), strict=True)
    assert result.missing_keys == [] and result.unexpected_keys == []
    x = torch.rand(1, 3, 26, 33)
    with torch.no_grad():
        assert torch.allclose(port(x), reference(x), atol=1e-6)


@pytest.mark.parametrize("scale", [2, 3, 4])
def test_tiled_forward_matches_untiled(scale) -> None:
    """Sharpened SE gates and a half-dark frame: per-tile squeezes miss by >1e-4 here."""
    net = _net(scale)
    with torch.no_grad():
        for block in net.se_blocks():
            block.conv1.weight.mul_(50)
            block.conv2.weight.mul_(50)
    x = torch.rand(1, 3, 37, 50)
    x[:, :, :, 25:] *= 0.1
    with torch.no_grad():
        whole = net(x)
        tiled = forward_tiled(net, x, tile=16)
    assert tiled.shape == whole.shape == (1, 3, 37 * scale, 50 * scale)
    assert (tiled - whole).abs().max() < 1e-5
    assert all(block.mean is None and not block.capture for block in net.se_blocks())


@pytest.mark.parametrize("scale", [2, 3, 4])
@pytest.mark.parametrize("size", [(1, 1), (7, 9), (21, 23), (25, 30)])
def test_small_and_odd_frames(scale, size) -> None:
    net = _net(scale)
    with torch.no_grad():
        out = forward_tiled(net, torch.rand(1, 3, *size), tile=16)
    assert out.shape == (1, 3, size[0] * scale, size[1] * scale)
    assert torch.isfinite(out).all()


def _pin_random(monkeypatch, tmp_path: Path, filename: str, scale: int) -> None:
    blob = tmp_path / f"state-{scale}.pth"
    torch.save(_net(scale, seed=7).state_dict(), blob)
    payload = blob.read_bytes()
    entry = dataclasses.replace(WEIGHTS[filename], sha256=hashlib.sha256(payload).hexdigest(), size=len(payload))
    monkeypatch.setitem(WEIGHTS, filename, entry)
    monkeypatch.setattr(
        "middleware.src.services.media.gif_upscale.policy._download",
        lambda _url, destination, _progress=None: destination.write_bytes(payload),
    )
    monkeypatch.setattr("middleware.src.comfy_matrix.try_admit", lambda *_a, **_k: None)
    monkeypatch.setattr("middleware.src.comfy_matrix.gpu_lease.release", lambda *_a, **_k: None)


def test_upscale_refuses_other_scales_and_an_offline_miss(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "offline")
    frame = np.zeros((4, 4, 4), dtype=np.float32)
    with pytest.raises(AlgorithmError, match="offline"):
        get_algorithm("realcugan-3x").upscale([frame], 3.0, {})
    _isolate(monkeypatch, tmp_path, "on_demand")
    with pytest.raises(AlgorithmError, match="supports scales 3.0"):
        get_algorithm("realcugan-3x").upscale([frame], 2.0, {})


def test_large_frame_runs_tiled_with_nearest_alpha(tmp_path, monkeypatch) -> None:
    cache = _isolate(monkeypatch, tmp_path, "on_demand")
    _pin_random(monkeypatch, tmp_path, "up2x-latest-denoise1x.pth", 2)
    monkeypatch.setattr(realcugan, "_TILE", 16)
    rng = np.random.default_rng(0)
    frame = rng.random((22, 35, 4)).astype(np.float32)
    frame[:, :, 3] = 0.0
    frame[5:, 7:, 3] = 1.0
    out = get_algorithm("realcugan-2x-denoise1x").upscale([frame], 2.0, {})
    assert (cache / "up2x-latest-denoise1x.pth").is_file()
    assert out[0].shape == (44, 70, 4)
    assert out[0].dtype == np.float32
    assert set(np.unique(out[0][:, :, 3])) == {0.0, 1.0}
    assert out[0][9, 13, 3] == 0.0 and out[0][10, 14, 3] == 1.0
    with torch.no_grad():
        net = _net(2, seed=7)
        rgb = torch.from_numpy(np.ascontiguousarray(frame[:, :, :3].transpose(2, 0, 1))).unsqueeze(0)
        expected = net(rgb).clamp(0, 1).squeeze(0).numpy().transpose(1, 2, 0)
    # The backend runs on a GPU when one is present and the reference on CPU; float32 kernels differ
    # by ~1e-5 there, far below a tile seam.
    assert np.allclose(out[0][:, :, :3], expected, atol=1e-4)


def _gif(path: Path, width: int, height: int, frames: int) -> None:
    images = []
    for index in range(frames):
        image = Image.new("P", (width, height), 0)
        image.putpalette([0, 0, 0, 200, 40, 40, 40, 200, 40, 40, 40, 200] + [0] * (256 - 4) * 3)
        for y in range(height):
            for x in range(width):
                image.putpixel((x, y), 0 if (x == 0 and y == 0) else 1 + (x + y + index) % 3)
        images.append(image)
    images[0].save(
        path, save_all=True, append_images=images[1:], duration=[30, 70][:frames], loop=3, transparency=0, disposal=2
    )


def test_resample_gif_keeps_transparency(tmp_path, monkeypatch) -> None:
    from middleware.src.services.media.gif_upscale.pipeline import resample_gif

    _isolate(monkeypatch, tmp_path, "on_demand")
    _pin_random(monkeypatch, tmp_path, "up4x-latest-conservative.pth", 4)
    source = tmp_path / "in.gif"
    output = tmp_path / "out.gif"
    _gif(source, 5, 3, 2)
    result = resample_gif(str(source), str(output), {"mode": "factor", "factor": 4, "algorithm": "realcugan-4x"})
    assert result["success"] is True, result
    with Image.open(output) as gif:
        assert gif.size == (20, 12)
        assert gif.n_frames == 2
        for index in range(2):
            gif.seek(index)
            rgba = gif.convert("RGBA")
            assert rgba.getpixel((0, 0))[3] == 0
            assert rgba.getpixel((3, 3))[3] == 0
            assert rgba.getpixel((4, 0))[3] == 255
            assert rgba.getpixel((19, 11))[3] == 255


@pytest.mark.parametrize("filename", sorted(_IDS.values()))
def test_real_pinned_file_strict_loads(filename) -> None:
    path = Path.home() / ".cache" / "image-toolkit" / "gif-upscale" / filename
    if not path.is_file():
        pytest.skip(f"{filename} is not cached")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == WEIGHTS[filename].sha256
    net = _NETS[int(filename[2])]()
    result = net.load_state_dict(torch.load(path, map_location="cpu"), strict=True)
    assert result.missing_keys == [] and result.unexpected_keys == []
    flat = torch.full((1, 3, 24, 24), 0.5)
    with torch.no_grad():
        out = net.eval()(flat)
    # A trained net keeps a flat grey roughly grey; a misloaded one does not.
    assert (out - 0.5).abs().max() < 0.05
