"""APISR RRDB 2x/4x and GRL 4x (#1137): tiny generated checkpoints, no download."""

from __future__ import annotations

import dataclasses
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import torch
from middleware.src.models.wrappers.esrgan_wrapper import RRDBNet
from middleware.src.services.media.gif_upscale.base import AlgorithmError
from middleware.src.services.media.gif_upscale.licenses import LICENSES
from middleware.src.services.media.gif_upscale.neural import apisr
from middleware.src.services.media.gif_upscale.neural.realesrgan_photo import RRDBNetX2
from middleware.src.services.media.gif_upscale.policy import cache_dir
from middleware.src.services.media.gif_upscale.registry import get_algorithm, list_algorithms
from middleware.src.services.media.gif_upscale.weights import WEIGHTS
from PIL import Image

_ROOT = Path(__file__).resolve().parents[4]

_SPECS = {spec.algorithm_id: spec for spec in apisr.MODELS}
_TINY_GRL = {"depths": [1], "num_heads_window": [1], "num_heads_stripe": [1], "embed_dim": 16}


def _isolate(monkeypatch, cache, policy: str) -> None:
    monkeypatch.setenv("IMAGE_TOOLKIT_GIF_UPSCALE_WEIGHTS_POLICY", policy)
    monkeypatch.setenv("IMAGE_TOOLKIT_GIF_UPSCALE_CACHE", str(cache))
    monkeypatch.setattr("middleware.src.services.media.gif_upscale.weights.hub_root", lambda: cache / "no-hub")


def _no_lease(monkeypatch) -> list[str]:
    owners: list[str] = []
    monkeypatch.setattr("middleware.src.comfy_matrix.try_admit", lambda owner, **_k: owners.append(owner))
    monkeypatch.setattr("middleware.src.comfy_matrix.gpu_lease.release", lambda owner: owners.append(owner))
    return owners


def _no_download(monkeypatch) -> None:
    def boom(*_args, **_kwargs):
        raise AssertionError("a weight was downloaded")

    monkeypatch.setattr("middleware.src.services.media.gif_upscale.policy._download", boom)


def _tiny_grl(monkeypatch) -> torch.nn.Module:
    for key, value in _TINY_GRL.items():
        monkeypatch.setitem(apisr.GRL_KWARGS, key, value)
    return apisr.grl_class()(**apisr.GRL_KWARGS)


def _apisr_blob(model: torch.nn.Module, extra: dict | None = None) -> dict:
    """APISR's file layout: ``model_state_dict``, here with torch.compile's key prefix."""
    state = {f"_orig_mod.{key}": value for key, value in model.state_dict().items()}
    state.update(extra or {})
    return {"model_state_dict": state}


def _cache_file(monkeypatch, cache, algorithm_id: str, blob: dict) -> None:
    """Save ``blob`` under the pinned name and pin its hash, so resolve() accepts it offline."""
    filename = _SPECS[algorithm_id].filename
    cache.mkdir(parents=True, exist_ok=True)
    torch.save(blob, cache / filename)
    digest = hashlib.sha256((cache / filename).read_bytes()).hexdigest()
    monkeypatch.setitem(WEIGHTS, filename, dataclasses.replace(WEIGHTS[filename], sha256=digest))


def _frame(height: int, width: int, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    frame = rng.random((height, width, 4), dtype=np.float32)
    frame[:, :, 3] = (rng.random((height, width)) > 0.5).astype(np.float32)
    return frame


def test_rows_are_listed_with_the_apisr_license_and_offline_reasons(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "offline")
    rows = {row["id"]: row for row in list_algorithms()}
    for algorithm_id, scale in (("apisr-rrdb-2x", 2.0), ("apisr-rrdb-4x", 4.0), ("apisr-grl-4x", 4.0)):
        row = rows[algorithm_id]
        filename = _SPECS[algorithm_id].filename
        assert row["available"] is False
        assert algorithm_id in row["reason"] and filename in row["reason"] and "offline" in row["reason"]
        assert row["family"] == "apisr"
        assert row["content"] == "anime"
        assert row["kind"] == "neural"
        assert row["supports_scale"] == [scale]
        assert row["supports_downscale"] is False
        assert row["needs_gpu"] is True
        assert row["license"] == LICENSES["apisr"].spdx == "GPL-3.0-only"
        assert row["weights_sha256"] == WEIGHTS[filename].sha256
        assert WEIGHTS[filename].url.startswith("https://github.com/Kiteretsu77/APISR/releases/download/")


def test_on_demand_lists_a_pending_download_without_fetching(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "on_demand")
    _no_download(monkeypatch)
    rows = {row["id"]: row for row in list_algorithms()}
    for spec in apisr.MODELS:
        row = rows[spec.algorithm_id]
        assert row["available"] is True
        assert spec.filename in row["note"] and "downloads on first use" in row["note"]
    assert list(tmp_path.iterdir()) == []


def test_offline_run_raises_the_reason_and_does_not_download(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "offline")
    _no_download(monkeypatch)
    owners = _no_lease(monkeypatch)
    with pytest.raises(AlgorithmError, match="apisr-rrdb-4x weights are not cached .*offline"):
        get_algorithm("apisr-rrdb-4x").upscale([_frame(4, 4)], 4.0, {})
    assert owners == []


def test_wrong_scale_is_refused(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "offline")
    _cache_file(monkeypatch, tmp_path, "apisr-rrdb-2x", _apisr_blob(RRDBNetX2(num_feat=8, num_block=1, num_grow_ch=4)))
    with pytest.raises(AlgorithmError, match="supports scales 2"):
        get_algorithm("apisr-rrdb-2x").upscale([_frame(4, 4)], 4.0, {})


@pytest.mark.parametrize(
    ("algorithm_id", "network", "scale"),
    [("apisr-rrdb-2x", RRDBNetX2, 2), ("apisr-rrdb-4x", RRDBNet, 4)],
)
def test_rrdb_strict_loads_width_and_blocks_from_the_keys(tmp_path, monkeypatch, algorithm_id, network, scale) -> None:
    _isolate(monkeypatch, tmp_path, "offline")
    owners = _no_lease(monkeypatch)
    _cache_file(monkeypatch, tmp_path, algorithm_id, _apisr_blob(network(num_feat=8, num_block=2, num_grow_ch=4)))
    frame = _frame(5, 7)
    out = get_algorithm(algorithm_id).upscale([frame], float(scale), {})
    assert len(out) == 1 and out[0].shape == (5 * scale, 7 * scale, 4)
    assert out[0].dtype == np.float32 and np.isfinite(out[0]).all()
    assert out[0][:, :, :3].min() >= 0.0 and out[0][:, :, :3].max() <= 1.0
    expected_alpha = np.repeat(np.repeat(frame[:, :, 3], scale, axis=0), scale, axis=1)
    np.testing.assert_array_equal(out[0][:, :, 3], expected_alpha)
    assert owners == [f"gif-upscale-{algorithm_id}"] * 2


def test_rrdb_reads_its_geometry_from_the_state_dict() -> None:
    spec = _SPECS["apisr-rrdb-4x"]
    state = RRDBNet(num_feat=8, num_block=3, num_grow_ch=4).state_dict()
    model = apisr.load_rrdb(apisr.unwrap_state({"model_state_dict": dict(state)}, spec), spec)
    assert len(model.body) == 3
    assert model.conv_first.out_channels == 8
    assert model.body[0].rdb1.conv1.out_channels == 4


def test_rrdb_scale_mismatch_names_the_file(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "offline")
    _no_lease(monkeypatch)
    _cache_file(monkeypatch, tmp_path, "apisr-rrdb-2x", _apisr_blob(RRDBNet(num_feat=8, num_block=1, num_grow_ch=4)))
    with pytest.raises(AlgorithmError, match="expects a 2x RRDBNet .*2x_APISR_RRDB_GAN_generator.pth has 3"):
        get_algorithm("apisr-rrdb-2x").upscale([_frame(4, 4)], 2.0, {})


def test_extra_keys_fail_the_strict_load(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "offline")
    _no_lease(monkeypatch)
    blob = _apisr_blob(RRDBNet(num_feat=8, num_block=1, num_grow_ch=4), {"stray.weight": torch.zeros(1)})
    _cache_file(monkeypatch, tmp_path, "apisr-rrdb-4x", blob)
    with pytest.raises(AlgorithmError, match="do not match the network"):
        get_algorithm("apisr-rrdb-4x").upscale([_frame(4, 4)], 4.0, {})


def test_grl_strict_loads_and_drops_the_saved_attention_buffers(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "offline")
    owners = _no_lease(monkeypatch)
    model = _tiny_grl(monkeypatch)
    # APISR's GRL saves its tables and masks; spandrel's are not persistent.
    buffers = {name: tensor.clone() for name, tensor in model.named_buffers() if name.startswith(("table_", "mask_"))}
    assert buffers
    _cache_file(monkeypatch, tmp_path, "apisr-grl-4x", _apisr_blob(model, buffers))
    out = get_algorithm("apisr-grl-4x").upscale([_frame(9, 13)], 4.0, {})
    assert out[0].shape == (36, 52, 4)
    assert np.isfinite(out[0]).all()
    assert owners == ["gif-upscale-apisr-grl-4x"] * 2


def test_grl_keeps_apisr_stripe_shift_off() -> None:
    assert apisr.GRL_KWARGS["stripe_shift"] is False
    assert apisr.GRL_KWARGS["anchor_window_down_factor"] == 2


def test_grl_without_spandrel_is_unavailable_with_a_reason(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "on_demand")

    monkeypatch.setattr(apisr, "spandrel_installed", lambda: False)
    rows = {row["id"]: row for row in list_algorithms()}
    assert rows["apisr-grl-4x"]["available"] is False
    assert "spandrel" in rows["apisr-grl-4x"]["reason"]
    assert rows["apisr-rrdb-4x"]["available"] is True


def test_listing_does_not_import_spandrel() -> None:
    # The Sampler lists algorithms on the GUI thread; importing spandrel there costs seconds.
    code = (
        "import sys\n"
        "from middleware.src.services.media.gif_upscale.registry import list_algorithms\n"
        "rows = {r['id']: r for r in list_algorithms()}\n"
        "assert 'apisr-grl-4x' in rows\n"
        "print(sorted(m for m in sys.modules if m.split('.')[0] == 'spandrel'))\n"
    )
    env = {**os.environ, "CUDA_VISIBLE_DEVICES": ""}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120, cwd=_ROOT)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"


@pytest.mark.parametrize(("network", "scale"), [(RRDBNetX2, 2), (RRDBNet, 4)])
def test_rrdb_tiled_matches_untiled(network, scale) -> None:
    torch.manual_seed(0)
    model = network(num_feat=8, num_block=1, num_grow_ch=4)
    spec = dataclasses.replace(_SPECS[f"apisr-rrdb-{scale}x"], tile=1000)
    # Larger than tile + 2*pad, so inner tiles start past the frame edge.
    frame = _frame(121, 101, seed=1)
    whole = apisr.infer(model, [frame], spec)[0]
    # One RRDB reaches ~17 source px (34 for 2x, whose body runs at half size).
    tiled = apisr.infer(model, [frame], dataclasses.replace(spec, tile=16, pad=40))[0]
    assert tiled.shape == whole.shape == (121 * scale, 101 * scale, 4)
    np.testing.assert_allclose(tiled, whole, atol=1e-5)


@pytest.mark.parametrize("size", [(1, 1), (1, 3), (3, 1), (2, 3), (3, 5)])
def test_tiny_frames_scale(monkeypatch, size) -> None:
    height, width = size
    models = {
        "apisr-rrdb-2x": RRDBNetX2(num_feat=8, num_block=1, num_grow_ch=4),
        "apisr-rrdb-4x": RRDBNet(num_feat=8, num_block=1, num_grow_ch=4),
        "apisr-grl-4x": _tiny_grl(monkeypatch),
    }
    for algorithm_id, model in models.items():
        scale = _SPECS[algorithm_id].scale
        out = apisr.infer(model, [_frame(height, width)], _SPECS[algorithm_id])[0]
        assert out.shape == (height * scale, width * scale, 4), algorithm_id
        assert np.isfinite(out).all()


def test_grl_tiles_cover_the_frame(monkeypatch) -> None:
    """GRL windows move with the tile origin, so tiles cannot match the whole frame exactly."""
    model = _tiny_grl(monkeypatch)
    spec = dataclasses.replace(_SPECS["apisr-grl-4x"], tile=16, pad=8)
    out = apisr.infer(model, [_frame(23, 19)], spec)[0]
    assert out.shape == (92, 76, 4)
    assert np.isfinite(out).all()


def test_one_frame_gif_runs_through_resample(tmp_path, monkeypatch) -> None:
    from middleware.src.services.media.subtabs import resample

    _isolate(monkeypatch, tmp_path / "cache", "offline")
    _no_lease(monkeypatch)
    _cache_file(
        monkeypatch, tmp_path / "cache", "apisr-rrdb-2x", _apisr_blob(RRDBNetX2(num_feat=8, num_block=1, num_grow_ch=4))
    )
    source = tmp_path / "one.gif"
    Image.new("RGB", (7, 5), (200, 40, 90)).save(source, format="GIF")
    output = tmp_path / "out.gif"
    result = resample(
        {"input_path": str(source), "output_path": str(output), "factor": 2, "algorithm": "apisr-rrdb-2x"}
    )
    assert result["success"] is True, result
    with Image.open(output) as image:
        assert image.size == (14, 10)
        assert getattr(image, "n_frames", 1) == 1


@pytest.mark.parametrize("algorithm_id", ["apisr-rrdb-2x", "apisr-rrdb-4x", "apisr-grl-4x"])
def test_official_checkpoint_strict_loads(algorithm_id) -> None:
    spec = _SPECS[algorithm_id]
    path = cache_dir() / spec.filename
    if not path.is_file():
        pytest.skip(f"{spec.filename} is not cached")
    if hashlib.sha256(path.read_bytes()).hexdigest() != WEIGHTS[spec.filename].sha256:
        pytest.skip(f"cached {spec.filename} does not match the pin")
    state = apisr._read(path, spec)
    model = spec.load(state, spec)
    if spec.load is apisr.load_grl:
        # The saved tables and masks pin window, stripe and anchor settings.
        rebuilt = dict(model.named_buffers())
        saved = [key for key in state if key.startswith(("table_", "index_", "mask_"))]
        assert len(saved) == 13
        for key in saved:
            assert torch.equal(rebuilt[key].to(state[key].dtype), state[key]), key
    else:
        assert len(model.body) == 6
        with torch.no_grad():
            assert model(torch.rand(1, 3, 6, 5)).shape == (1, 3, 6 * spec.scale, 5 * spec.scale)
