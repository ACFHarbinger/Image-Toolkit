"""Real-ESRGAN SRVGG/RRDB rows: availability per policy, no real download, no 23-block run."""

from __future__ import annotations

import importlib

import torch
from middleware.src.models.wrappers.esrgan_wrapper import RRDB, RRDBNet
from middleware.src.services.media.gif_upscale.neural.realesrgan_photo import (
    RRDBNetX2,
    SRVGGNetCompact,
)
from middleware.src.services.media.gif_upscale.registry import list_algorithms
from middleware.src.services.media.gif_upscale.weights import WEIGHTS

_IDS = ("realesrgan-x4plus", "realesrgan-x2plus", "realesrgan-general-x4v3", "realesrgan-animevideov3")
_FILES = {
    "realesrgan-x4plus": "RealESRGAN_x4plus.pth",
    "realesrgan-x2plus": "RealESRGAN_x2plus.pth",
    "realesrgan-general-x4v3": "realesr-general-x4v3.pth",
    "realesrgan-animevideov3": "realesr-animevideov3.pth",
}


def _isolate(monkeypatch, cache, policy: str) -> None:
    """Point both the GIF cache and the Hugging Face hub at tmp, whatever this machine has cached."""
    monkeypatch.setenv("IMAGE_TOOLKIT_GIF_UPSCALE_WEIGHTS_POLICY", policy)
    monkeypatch.setenv("IMAGE_TOOLKIT_GIF_UPSCALE_CACHE", str(cache))
    monkeypatch.setattr("middleware.src.services.media.gif_upscale.weights.hub_root", lambda: cache / "no-hub")


def _offline_cache(monkeypatch, cache) -> None:
    _isolate(monkeypatch, cache, "offline")


def test_photo_ids_are_listed_and_unavailable_without_files(tmp_path, monkeypatch) -> None:
    _offline_cache(monkeypatch, tmp_path)
    rows = {row["id"]: row for row in list_algorithms()}
    expected = {
        "realesrgan-x4plus": ([4.0], 2500),
        "realesrgan-x2plus": ([2.0], 2500),
        "realesrgan-general-x4v3": ([4.0], 800),
        "realesrgan-animevideov3": ([4.0], 600),
    }
    for algorithm_id, (scales, vram) in expected.items():
        row = rows[algorithm_id]
        assert row["available"] is False
        reason = row["reason"]
        assert algorithm_id in reason
        assert _FILES[algorithm_id] in reason
        assert "offline" in reason
        assert row["content"] == ("anime" if algorithm_id == "realesrgan-animevideov3" else "realistic")
        assert row["kind"] == "neural"
        assert row["family"] == "realesrgan"
        assert row["containers"] == ["gif", "still"]
        assert row["supports_downscale"] is False
        assert row["needs_gpu"] is True
        assert row["license"] == "BSD-3-Clause"
        assert row["weights_sha256"] == WEIGHTS[_FILES[algorithm_id]].sha256
        assert row["supports_scale"] == scales
        assert row["vram_mb_estimate"] == vram


def test_on_demand_missing_file_is_available_and_listing_does_not_fetch(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "on_demand")

    def boom(*_args, **_kwargs):
        raise AssertionError("listing downloaded a weight")

    monkeypatch.setattr("middleware.src.services.media.gif_upscale.policy._download", boom)
    rows = {row["id"]: row for row in list_algorithms()}
    for algorithm_id in _IDS:
        row = rows[algorithm_id]
        assert row["available"] is True
        assert row["reason"] == ""
        assert _FILES[algorithm_id] in row["note"]
        assert "downloads on first use" in row["note"]
    assert list(tmp_path.iterdir()) == []


def test_tiny_networks_scale_an_8px_frame() -> None:
    sample = torch.rand(1, 3, 8, 8)
    with torch.no_grad():
        times_four = RRDBNet(num_feat=64, num_block=1, num_grow_ch=32)(sample)
        times_two = RRDBNetX2(num_block=1)(sample)
        general = SRVGGNetCompact(num_feat=64, num_conv=2, upscale=4)(sample)
    assert times_four.shape == (1, 3, 32, 32)
    assert times_two.shape == (1, 3, 16, 16)
    assert general.shape == (1, 3, 32, 32)
    assert torch.isfinite(times_four).all()
    assert torch.isfinite(times_two).all()
    assert torch.isfinite(general).all()


def test_x2plus_strict_loads_official_checkpoint_shapes() -> None:
    block = RRDB(num_feat=64, num_grow_ch=32)
    state = {f"body.0.{name}": tensor for name, tensor in block.state_dict().items()}
    state["conv_first.weight"] = torch.zeros(64, 12, 3, 3)
    state["conv_first.bias"] = torch.zeros(64)
    for name in ("conv_body", "conv_up1", "conv_up2", "conv_hr"):
        state[f"{name}.weight"] = torch.zeros(64, 64, 3, 3)
        state[f"{name}.bias"] = torch.zeros(64)
    state["conv_last.weight"] = torch.zeros(3, 64, 3, 3)
    state["conv_last.bias"] = torch.zeros(3)
    assert state["conv_first.weight"].shape == (64, 12, 3, 3)
    assert state["conv_first.bias"].shape == (64,)
    assert state["conv_up1.weight"].shape == (64, 64, 3, 3)
    assert state["conv_up2.weight"].shape == (64, 64, 3, 3)
    assert "body.0.rdb1.conv1.weight" in state

    net = RRDBNetX2(num_block=1)
    loaded = net.load_state_dict(state, strict=True)
    assert loaded.missing_keys == []
    assert loaded.unexpected_keys == []
    with torch.no_grad():
        odd = net(torch.zeros(1, 3, 5, 7))
    assert odd.shape == (1, 3, 10, 14)


def test_cached_state_dict_marks_the_row_available(tmp_path, monkeypatch) -> None:
    _offline_cache(monkeypatch, tmp_path)
    torch.save(RRDBNet(num_block=1).state_dict(), tmp_path / _FILES["realesrgan-x4plus"])
    torch.save(RRDBNetX2(num_block=1).state_dict(), tmp_path / _FILES["realesrgan-x2plus"])
    torch.save(SRVGGNetCompact(num_conv=2).state_dict(), tmp_path / _FILES["realesrgan-general-x4v3"])
    torch.save(SRVGGNetCompact(num_conv=2).state_dict(), tmp_path / _FILES["realesrgan-animevideov3"])
    rows = {row["id"]: row for row in list_algorithms()}
    for algorithm_id in _IDS:
        assert rows[algorithm_id]["available"] is True
        assert rows[algorithm_id]["reason"] == ""
        assert rows[algorithm_id]["note"] == ""


def test_import_does_not_call_huggingface(monkeypatch, tmp_path) -> None:
    _offline_cache(monkeypatch, tmp_path)

    def boom(*_args, **_kwargs):
        raise AssertionError("huggingface_hub.hf_hub_download was called")

    monkeypatch.setattr("huggingface_hub.hf_hub_download", boom)
    module = importlib.import_module("middleware.src.services.media.gif_upscale.neural.realesrgan_photo")
    assert module.RRDBNetX2 is RRDBNetX2
    rows = {row["id"]: row for row in list_algorithms()}
    assert rows["realesrgan-x4plus"]["available"] is False
