"""AnimeSR recurrent backend (#1141): port shape, recurrence, held frames, tiling, availability."""

from __future__ import annotations

import numpy as np
import pytest
import torch
import torch.nn.functional as F
from middleware.src.services.media.gif_upscale import registry
from middleware.src.services.media.gif_upscale.base import AlgorithmError, ResampleCancelled
from middleware.src.services.media.gif_upscale.neural import animesr
from middleware.src.services.media.gif_upscale.policy import cache_dir
from middleware.src.services.media.gif_upscale.weights import WEIGHTS


def _isolate(monkeypatch, cache, policy: str) -> None:
    monkeypatch.setenv("IMAGE_TOOLKIT_GIF_UPSCALE_WEIGHTS_POLICY", policy)
    monkeypatch.setenv("IMAGE_TOOLKIT_GIF_UPSCALE_CACHE", str(cache))
    monkeypatch.setattr("middleware.src.services.media.gif_upscale.weights.hub_root", lambda: cache / "no-hub")


def _tiny(seed: int = 0) -> animesr.MSRSWVSR:
    torch.manual_seed(seed)
    return animesr.MSRSWVSR(num_feat=8, num_block=(2, 1, 1)).eval()


def _smooth_clip(count: int, height: int, width: int) -> list[np.ndarray]:
    y, x = np.mgrid[0:height, 0:width].astype(np.float32)
    frames = []
    for t in range(count):
        r = 0.5 + 0.4 * np.sin((x + 3 * t) / 9.0)
        g = 0.5 + 0.4 * np.cos((y - 2 * t) / 7.0)
        b = 0.5 + 0.3 * np.sin((x + y + t) / 11.0)
        frames.append(np.dstack([r, g, b]).astype(np.float32))
    return frames


def _rgba(rgb: np.ndarray, alpha: np.ndarray | None = None) -> np.ndarray:
    if alpha is None:
        alpha = np.ones(rgb.shape[:2], dtype=np.float32)
    return np.dstack([rgb, alpha]).astype(np.float32)


def test_full_model_matches_upstream_checkpoint_shapes() -> None:
    state = animesr.build_model().state_dict()
    assert len(state) == 50
    assert tuple(state["recurrent_cell.conv_s1_first.0.weight"].shape) == (64, 121, 3, 3)
    assert tuple(state["recurrent_cell.fusion.0.weight"].shape) == (224, 192, 3, 3)
    assert tuple(state["recurrent_cell.fusion.2.weight"].shape) == (112, 224, 3, 3)
    assert "recurrent_cell.body_s4_first.1.conv2.bias" in state


def test_pixel_unshuffle_matches_torch() -> None:
    x = torch.rand(1, 3, 16, 12)
    assert torch.equal(animesr.pixel_unshuffle(x, 4), F.pixel_unshuffle(x, 4))


def test_strict_load_of_generated_state_dict(tmp_path) -> None:
    source = animesr.build_model()
    path = tmp_path / "w.pth"
    torch.save({"params_ema": source.state_dict()}, path)
    target = animesr.build_model()
    target.load_state_dict(animesr.load_state(path), strict=True)
    for key, value in source.state_dict().items():
        assert torch.equal(value, target.state_dict()[key])
    torch.save([1, 2], path)
    with pytest.raises(AlgorithmError, match="not a state dict"):
        animesr.load_state(path)


def test_cell_loop_matches_upstream_forward_on_three_frames() -> None:
    model = _tiny()
    rgb = _smooth_clip(3, 8, 12)
    with torch.no_grad():
        ours = animesr.upscale_clip(model, rgb)
        clip = torch.stack([torch.from_numpy(f.transpose(2, 0, 1)) for f in rgb]).unsqueeze(0)
        reference = model(clip)[0].clamp(0, 1)
    assert len(ours) == 3
    for index, frame in enumerate(ours):
        assert frame.shape == (32, 48, 3)
        np.testing.assert_allclose(frame, reference[index].permute(1, 2, 0).numpy(), atol=1e-6)
    # The recurrence carries state: frame 1 differs from running it alone.
    with torch.no_grad():
        alone = animesr.upscale_clip(model, [rgb[1]])
    assert not np.allclose(alone[0], ours[1], atol=1e-4)


def test_held_frames_reuse_the_previous_output(monkeypatch) -> None:
    model = _tiny()
    a, b = _smooth_clip(2, 8, 8)
    frames = [_rgba(a), _rgba(a), _rgba(b), _rgba(b, np.zeros((8, 8), np.float32))]
    assert animesr.distinct_frames([f[:, :, :3] for f in frames]) == ([0, 2], [0, 0, 1, 1])
    out = animesr._run(model, frames, {})
    assert np.array_equal(out[0], out[1])
    np.testing.assert_array_equal(out[2][:, :, :3], out[3][:, :, :3])
    assert out[2][:, :, 3].min() == 1.0 and out[3][:, :, 3].max() == 0.0
    with torch.no_grad():
        # _run uses a GPU when one is present; compare on the same device, since float32 kernels differ.
        device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        collapsed = animesr.upscale_clip(model.to(device), [a, b], device=device)
        model.to("cpu")
    np.testing.assert_array_equal(out[2][:, :, :3], collapsed[1])


def test_odd_size_is_padded_then_cropped_with_nearest_alpha() -> None:
    model = _tiny()
    rgb = _smooth_clip(2, 5, 7)
    alpha = np.zeros((5, 7), np.float32)
    alpha[1:3, 2:6] = 1.0
    out = animesr._run(model, [_rgba(f, alpha) for f in rgb], {})
    assert [f.shape for f in out] == [(20, 28, 4)] * 2
    expected = np.repeat(np.repeat(alpha, 4, axis=0), 4, axis=1)
    np.testing.assert_array_equal(out[0][:, :, 3], expected)
    tiny = animesr._run(model, [_rgba(np.full((1, 1, 3), 0.5, np.float32))], {})
    assert tiny[0].shape == (4, 4, 4)


def test_aligned_spans_cover_with_overlap_on_multiples_of_four() -> None:
    for length in (68, 100, 256, 260, 1000):
        spans = animesr.aligned_spans(length, 64, 16)
        assert spans[0][0] == 0 and spans[-1][1] == length
        for (start, end), (next_start, _) in zip(spans, spans[1:], strict=False):
            assert start % 4 == 0 and end % 4 == 0
            assert end - next_start >= 16


def test_tiled_matches_untiled() -> None:
    model = _tiny()
    rgb = _smooth_clip(3, 72, 88)
    with torch.no_grad():
        whole = animesr.upscale_clip(model, rgb, tile=128)
        single = animesr.upscale_clip(model, rgb, tile=88, overlap=16)
        tiled = animesr.upscale_clip(model, rgb, tile=40, overlap=24)
    for a, b in zip(whole, single, strict=True):
        np.testing.assert_array_equal(a, b)
    for a, b in zip(whole, tiled, strict=True):
        assert np.abs(a - b).max() < 2e-3


def test_out_of_memory_retries_the_clip_with_a_smaller_tile(monkeypatch) -> None:
    tiles: list[int] = []
    real = animesr.upscale_clip

    def flaky(model, rgb, *, tile, **kwargs):
        tiles.append(tile)
        if len(tiles) == 1:
            raise RuntimeError("CUDA out of memory")
        return real(model, rgb, tile=tile, **kwargs)

    monkeypatch.setattr(animesr, "upscale_clip", flaky)
    out = animesr._run(_tiny(), [_rgba(f) for f in _smooth_clip(2, 8, 8)], {})
    assert tiles == [256, 128] and len(out) == 2


def test_progress_reports_source_frames_and_can_cancel() -> None:
    frames = [_rgba(f) for f in _smooth_clip(2, 8, 8)]
    frames = [frames[0], frames[0], frames[1]]
    seen: list[tuple[str, int, int]] = []
    animesr._run(_tiny(), frames, {"params": {"progress": lambda *a: seen.append(a)}})
    assert seen == [("scale", 0, 3), ("scale", 2, 3)]

    def cancel(*_args):
        raise ResampleCancelled()

    with pytest.raises(ResampleCancelled):
        animesr._run(_tiny(), frames, {"params": {"progress": cancel}})


def test_row_and_offline_reason(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "offline")
    row = {r["id"]: r for r in registry.list_algorithms()}["animesr-4x"]
    assert row["available"] is False
    assert "animesr-4x" in row["reason"] and "AnimeSR_v2.pth" in row["reason"] and "offline" in row["reason"]
    assert row["content"] == "anime" and row["kind"] == "neural" and row["family"] == "animesr"
    assert row["needs_gpu"] is True and row["supports_scale"] == [4.0] and row["license"] == "Apache-2.0"
    assert row["weights_sha256"] == WEIGHTS["AnimeSR_v2.pth"].sha256
    assert registry.get_algorithm("animesr-4x").spec.temporal is True
    with pytest.raises(AlgorithmError, match="offline"):
        registry.get_algorithm("animesr-4x").upscale([_rgba(np.zeros((4, 4, 3), np.float32))], 4.0, {})


def test_on_demand_lists_without_fetching(tmp_path, monkeypatch) -> None:
    _isolate(monkeypatch, tmp_path, "on_demand")
    monkeypatch.setattr(
        "middleware.src.services.media.gif_upscale.policy._download",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("listing downloaded")),
    )
    row = {r["id"]: r for r in registry.list_algorithms()}["animesr-4x"]
    assert row["available"] is True and "downloads on first use" in row["note"]
    assert list(tmp_path.iterdir()) == []


def _fake_weights(monkeypatch, tmp_path, state: dict) -> None:
    _isolate(monkeypatch, tmp_path, "on_demand")
    path = tmp_path / "AnimeSR_v2.pth"
    torch.save(state, path)
    monkeypatch.setattr(animesr, "resolve", lambda *_a, **_k: path)
    monkeypatch.setattr("middleware.src.comfy_matrix.try_admit", lambda *_a, **_k: None)
    monkeypatch.setattr("middleware.src.comfy_matrix.gpu_lease.release", lambda *_a, **_k: None)


def test_upscale_end_to_end_with_generated_weights(tmp_path, monkeypatch) -> None:
    tiny = _tiny()
    _fake_weights(monkeypatch, tmp_path, tiny.state_dict())
    monkeypatch.setattr(animesr, "build_model", lambda: animesr.MSRSWVSR(num_feat=8, num_block=(2, 1, 1)))
    frames = [_rgba(f) for f in _smooth_clip(3, 6, 6)]
    out = registry.get_algorithm("animesr-4x").upscale(frames, 4.0, {})
    assert [f.shape for f in out] == [(24, 24, 4)] * 3
    with pytest.raises(AlgorithmError, match="supports scale"):
        registry.get_algorithm("animesr-4x").upscale(frames, 2.0, {})


def test_mismatched_weights_fail_closed(tmp_path, monkeypatch) -> None:
    _fake_weights(monkeypatch, tmp_path, _tiny().state_dict())
    with pytest.raises(AlgorithmError, match="do not match"):
        registry.get_algorithm("animesr-4x").upscale([_rgba(np.zeros((4, 4, 3), np.float32))], 4.0, {})


def test_published_checkpoint_loads_strictly_when_cached() -> None:
    path = cache_dir() / "AnimeSR_v2.pth"
    if not path.is_file():
        pytest.skip("AnimeSR_v2.pth is not cached")
    model = animesr.build_model()
    model.load_state_dict(animesr.load_state(path), strict=True)
    out = animesr._run(model, [_rgba(f) for f in _smooth_clip(2, 8, 8)], {})
    assert out[0].shape == (32, 32, 4) and np.isfinite(out[0]).all()
