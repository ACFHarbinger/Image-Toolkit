"""One Lanczos3-dering frame, not a corpus run."""

from __future__ import annotations

import time

import numpy as np
import pytest
from middleware.src.services.media.gif_upscale.classical import _resize
from middleware.src.services.media.gif_upscale.registry import get_algorithm

_LEVEL = 1.0 / 255.0


def _frame(height: int, width: int, *, alpha: float | np.ndarray, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    frame = rng.random((height, width, 4), dtype=np.float64).astype(np.float32)
    frame[..., 3] = np.float32(alpha)
    return frame


def _step(height: int, width: int, lo: float, hi: float, *, alpha: float = 1.0) -> np.ndarray:
    frame = np.full((height, width, 4), lo, dtype=np.float32)
    frame[:, width // 2 :, :3] = np.float32(hi)
    frame[..., 3] = np.float32(alpha)
    return frame


def _mask_reference(frame: np.ndarray, dst_w: int, dst_h: int) -> np.ndarray:
    """Today's tap-and-mask kernel, including premultiply, with no plan cache."""
    kernel = _resize.lanczos_kernel(3.0)
    premul = _resize._premultiply(np.asarray(frame, dtype=np.float32))
    src_h, src_w = premul.shape[:2]
    x_index, x_weight, x_valid = _resize._axis_plan(src_w, dst_w, 3.0, kernel, "lanczos3-dering")
    y_index, y_weight, y_valid = _resize._axis_plan(src_h, dst_h, 3.0, kernel, "lanczos3-dering")
    wide = _resize._apply_taps(premul, x_index, x_weight)
    tall = np.ascontiguousarray(np.swapaxes(wide, 0, 1))
    high = _resize._apply_taps(tall, y_index, y_weight)
    filtered = np.ascontiguousarray(np.swapaxes(high, 0, 1))
    _resize._clamp_rgb_to_neighborhood(filtered, premul[..., :3], y_index, y_valid, x_index, x_valid, "lanczos3-dering")
    return np.clip(_resize._unpremultiply(filtered), 0.0, 1.0).astype(np.float32)


def _upscale(frame: np.ndarray, size: tuple[int, int], params: dict | None = None, *, opts: dict | None = None):
    if opts is None:
        opts = {"size": size}
        if params is not None:
            opts["params"] = params
    out = get_algorithm("lanczos3-dering").upscale([frame], size[0] / frame.shape[1], opts)[0]
    return out, opts


def _visible_max_abs(actual: np.ndarray, reference: np.ndarray) -> float:
    visible = reference[..., 3] > 0.0
    if not np.any(visible):
        return 0.0
    return float(np.max(np.abs(actual[visible] - reference[visible])))


@pytest.mark.perf
def test_lanczos3_dering_one_frame_finishes_under_eight_seconds() -> None:
    frame = np.zeros((270, 480, 4), dtype=np.float32)
    frame[..., 3] = 1.0
    frame[:, 240:, :3] = 1.0
    started = time.perf_counter()
    out = get_algorithm("lanczos3-dering").upscale([frame], 2.0, {"size": (960, 540)})[0]
    elapsed = time.perf_counter() - started
    print(f"lanczos3-dering 480x270->960x540 {elapsed:.6f}s")
    assert elapsed < 8.0, f"lanczos3-dering took {elapsed:.3f}s"
    assert out.shape == (540, 960, 4)
    assert out.dtype == np.float32
    assert np.isfinite(out).all()
    assert float(out.min()) >= 0.0
    assert float(out.max()) <= 1.0
    edge = out[out.shape[0] // 2, :, 0]
    assert float(edge.min()) < 0.05
    assert float(edge.max()) > 0.95
    assert np.any((edge > 0.05) & (edge < 0.95))


def test_exact_matches_the_mask_kernel_bit_for_bit() -> None:
    opaque = _frame(12, 16, alpha=1.0, seed=0)
    translucent = _frame(12, 16, alpha=0.0, seed=1)
    translucent[..., 3] = np.linspace(0.15, 0.9, 16, dtype=np.float32)[None, :]
    for frame in (opaque, translucent):
        reference = _mask_reference(frame, 32, 24)
        fresh, fresh_opts = _upscale(frame, (32, 24), {"quality": "exact"})
        cached, _cached_opts = _upscale(frame, (32, 24), opts=fresh_opts)
        assert fresh_opts["_scale_path"] == "cpu-taps-mask"
        assert np.array_equal(fresh, reference)
        assert np.array_equal(cached, reference)
        assert fresh.shape == (24, 32, 4)
        assert fresh.dtype == np.float32
        assert np.isfinite(fresh).all()
        assert float(fresh.min()) >= 0.0
        assert float(fresh.max()) <= 1.0


def test_balanced_upscale_stays_within_one_level() -> None:
    frame = _step(12, 16, 0.0, 1.0)
    frame[:, :, 1] = 0.25
    frame[:, 8:, 1] = 0.75
    reference = _mask_reference(frame, 32, 24)
    started = time.perf_counter()
    out, opts = _upscale(frame, (32, 24))
    elapsed = time.perf_counter() - started
    diff = _visible_max_abs(out, reference)
    print(f"balanced vs exact max abs {diff:.3e} on 16x12->32x24 in {elapsed:.6f}s")
    assert opts["_scale_path"] == "cpu-sgemm-opencv"
    assert diff <= _LEVEL
    assert np.all(out[..., 3] == np.float32(1.0))
    assert out.shape == (24, 32, 4)
    assert np.isfinite(out).all()
    assert float(out.min()) >= 0.0 and float(out.max()) <= 1.0
    partial = _frame(12, 16, alpha=0.4, seed=2)
    partial_out, partial_opts = _upscale(partial, (32, 24), {"quality": "balanced"})
    partial_diff = _visible_max_abs(partial_out, _mask_reference(partial, 32, 24))
    print(f"balanced translucent max abs {partial_diff:.3e} on 16x12->32x24")
    assert partial_opts["_scale_path"] == "cpu-sgemm-opencv"
    assert partial_diff <= _LEVEL
    assert np.isfinite(partial_out).all()
    assert float(partial_out.min()) >= 0.0 and float(partial_out.max()) <= 1.0


def test_downscale_and_exact_quality_stay_on_the_mask_path() -> None:
    frame = _frame(12, 16, alpha=1.0, seed=3)
    down, down_opts = _upscale(frame, (8, 6), {"quality": "balanced"})
    assert down_opts["_scale_path"] == "cpu-taps-mask"
    assert np.array_equal(down, _mask_reference(frame, 8, 6))
    exact, exact_opts = _upscale(frame, (32, 24), {"quality": "exact"})
    assert exact_opts["_scale_path"] == "cpu-taps-mask"
    assert "sgemm" not in exact_opts["_scale_path"]
    omitted_down, omitted_opts = _upscale(frame, (8, 6))
    assert omitted_opts["_scale_path"] == "cpu-taps-mask"
    assert down.shape == (6, 8, 4) and np.isfinite(down).all()


def test_mismatched_window_and_missing_cv2_fall_back(monkeypatch) -> None:
    # 6->10 drops an in-range +3 tap, so the 6x6 box is not the active window.
    frame = _step(6, 8, 0.0, 1.0)
    out, opts = _upscale(frame, (16, 10), {"quality": "balanced"})
    assert opts["_scale_path"] == "cpu-taps-mask-fallback"
    assert np.array_equal(out, _mask_reference(frame, 16, 10))
    monkeypatch.setattr(_resize, "cv2", None)
    covered = _step(12, 16, 0.0, 1.0)
    fallback, fallback_opts = _upscale(covered, (32, 24), {"quality": "fast", "dering_strength": 0.25})
    assert fallback_opts["_scale_path"] == "cpu-taps-mask-fallback"
    assert np.array_equal(fallback, _mask_reference(covered, 32, 24))


def test_fast_strength_hard_clamp_matches_balanced_and_zero_does_not() -> None:
    frame = _step(12, 16, 0.2, 0.8)
    balanced, balanced_opts = _upscale(frame, (32, 24), {"quality": "balanced"})
    hard, hard_opts = _upscale(frame, (32, 24), {"quality": "fast", "dering_strength": 1})
    loose, loose_opts = _upscale(frame, (32, 24), {"quality": "fast", "dering_strength": 0})
    assert balanced_opts["_scale_path"] == "cpu-sgemm-opencv"
    assert hard_opts["_scale_path"] == "cpu-sgemm-opencv-strength"
    assert loose_opts["_scale_path"] == "cpu-sgemm-opencv-strength"
    assert np.array_equal(hard, balanced)
    assert _visible_max_abs(loose, _mask_reference(frame, 32, 24)) > _LEVEL
    assert float(loose.min()) >= 0.0 and float(loose.max()) <= 1.0
    assert np.all(loose[..., 3] == np.float32(1.0))


def test_plan_cache_is_bit_identical_for_other_scalers() -> None:
    frame = _frame(12, 16, alpha=0.5, seed=4)
    untouched = frame.copy()
    opts = {"size": (32, 24)}
    get_algorithm("lanczos3-dering").upscale([frame, frame], 2.0, opts)
    assert opts["_scale_path"] == "cpu-sgemm-opencv"
    cached = get_algorithm("catmull-rom").upscale([frame], 2.0, opts)[0]
    assert opts["_scale_path"] == "cpu-sgemm-opencv"
    fresh = get_algorithm("catmull-rom").upscale([frame], 2.0, {"size": (32, 24)})[0]
    assert np.array_equal(cached, fresh)
    assert np.array_equal(frame, untouched)
    other = {"size": (32, 24)}
    get_algorithm("bicubic-sharper").upscale([frame], 2.0, other)
    assert "_scale_path" not in other


def test_adversarial_geometries_and_alpha_match_reference():
    """#1152: phase, border and alpha errors can hide on even opaque images."""
    for height, width, size in ((1, 1, (3, 2)), (3, 5, (9, 7)), (7, 9, (13, 11)), (9, 7, (3, 4))):
        yy, xx = np.mgrid[:height, :width]
        for pattern in ("impulse", "checker", "transparent"):
            frame = np.zeros((height, width, 4), dtype=np.float32)
            frame[..., 3] = 1
            if pattern == "impulse":
                frame[height // 2, width // 2, :3] = 1
            else:
                frame[..., :3] = ((yy + xx) % 2)[..., None]
            if pattern == "transparent":
                frame[..., 3] = np.linspace(0, 1, width, dtype=np.float32)[None, :]
            reference = _mask_reference(frame, *size)
            for quality in ("exact", "balanced", "fast"):
                actual, opts = _upscale(frame, size, {"quality": quality})
                repeated, _ = _upscale(frame, size, opts=opts)
                assert np.isfinite(actual).all()
                np.testing.assert_array_equal(actual, repeated)
                np.testing.assert_allclose(actual[..., 3], reference[..., 3], atol=_LEVEL, rtol=0)
                visible = reference[..., 3] > 1e-6
                np.testing.assert_allclose(actual[..., :3][visible], reference[..., :3][visible], atol=_LEVEL, rtol=0)


def test_dering_strength_notes_name_what_ran() -> None:
    """#1167: a strength below 1 that a route ignores, and downscale aliasing, are named."""
    frame = _step(12, 16, 0.2, 0.8)
    _down, down_opts = _upscale(frame, (8, 6), {"quality": "fast", "dering_strength": 0.5})
    assert down_opts["_scale_path"] == "cpu-taps-mask"
    assert down_opts["_dering_note"] == "dering strength 0.5 not used: downscales keep the full clamp"
    assert down_opts["_alias_note"] == "dering on a downscale can alias"

    _balanced, balanced_opts = _upscale(frame, (32, 24), {"quality": "balanced", "dering_strength": 0.5})
    assert balanced_opts["_dering_note"] == "dering strength 0.5 not used: balanced keeps the full clamp"
    assert "_alias_note" not in balanced_opts

    _fast, fast_opts = _upscale(frame, (32, 24), {"quality": "fast", "dering_strength": 0.5})
    assert fast_opts["_scale_path"] == "cpu-sgemm-opencv-strength"
    assert "_dering_note" not in fast_opts and "_alias_note" not in fast_opts

    _full, full_opts = _upscale(frame, (8, 6), {"quality": "fast"})
    assert "_dering_note" not in full_opts
    assert full_opts["_alias_note"] == "dering on a downscale can alias"

    other = {"size": (8, 6), "params": {"quality": "fast", "dering_strength": 0.5}}
    get_algorithm("lanczos").upscale([frame], 0.5, other)
    assert "_dering_note" not in other and "_alias_note" not in other


def test_dering_strength_note_on_the_fallback_routes(monkeypatch) -> None:
    _out, opts = _upscale(_step(6, 8, 0.0, 1.0), (16, 10), {"quality": "fast", "dering_strength": 0.25})
    assert opts["_scale_path"] == "cpu-taps-mask-fallback"
    assert opts["_dering_note"] == f"dering strength 0.25 not used: {_resize._WINDOW_UNFIT}"
    monkeypatch.setattr(_resize, "cv2", None)
    _out, opts = _upscale(_step(12, 16, 0.0, 1.0), (32, 24), {"quality": "fast", "dering_strength": 0.25})
    assert opts["_dering_note"] == "dering strength 0.25 not used: OpenCV is missing"


def test_note_dering_follows_the_gpu_route() -> None:
    """gpu_batch passes its own window check; the helper is the whole GPU change."""
    opts = {"params": {"dering_strength": 0.5}}
    _resize.note_dering(opts, "fast", False, None)
    assert "_dering_note" not in opts
    _resize.note_dering(opts, "fast", False, _resize._WINDOW_UNFIT)
    assert opts["_dering_note"] == f"dering strength 0.5 not used: {_resize._WINDOW_UNFIT}"
    _resize.note_dering(opts, "exact", True, _resize._WINDOW_UNFIT)
    assert opts["_dering_note"] == "dering strength 0.5 not used: exact keeps the full clamp"
    assert opts["_alias_note"] == "dering on a downscale can alias"
    _resize.note_dering(opts, "fast", False, None)
    assert "_dering_note" not in opts and "_alias_note" not in opts


def test_finish_messages_carry_the_dering_notes(tmp_path) -> None:
    from middleware.src.services.media.gif_upscale.pipeline import resample_gif, resample_still
    from PIL import Image

    source = tmp_path / "clip.gif"
    frames = [Image.new("RGB", (16, 12), color) for color in ((200, 40, 40), (40, 40, 200))]
    frames[0].save(source, format="GIF", save_all=True, append_images=frames[1:], duration=40, loop=0)
    params = {"algorithm": "lanczos3-dering", "quality": "fast", "dering_strength": 0.5, "factor": 0.5}
    result = resample_gif(str(source), str(tmp_path / "down.gif"), dict(params))
    assert result["success"] is True, result["message"]
    assert result["notes"] == [
        "dering strength 0.5 not used: downscales keep the full clamp",
        "dering on a downscale can alias",
    ]
    assert "note=dering strength 0.5 not used: downscales keep the full clamp" in result["message"]
    assert "note=dering on a downscale can alias" in result["message"]

    still = tmp_path / "still.png"
    frames[0].save(still)
    for frame in frames:
        frame.close()
    still_result = resample_still(str(still), str(tmp_path / "still-down.png"), dict(params))
    assert still_result["success"] is True
    assert still_result["notes"] == result["notes"]
    assert "note=dering on a downscale can alias" in still_result["message"]

    up = resample_gif(str(source), str(tmp_path / "up.gif"), {**params, "factor": 2})
    assert up["notes"] == [] and "note=" not in up["message"]


def test_gpu_leases_keep_the_dering_notes_on_the_callers_opts(monkeypatch) -> None:
    """A pinned device under an arbiter, and two devices, lease on per-device copies of opts."""
    from types import SimpleNamespace

    from middleware.src.core.gpu_lease_arbiter import GpuLeaseArbiter
    from middleware.src.services.media.gif_upscale import gpu_schedule

    def fake_acquire(**kwargs):
        # Stands in for GpuResampleSession.__init__, which notes on the dict it receives.
        _resize.note_dering(kwargs["opts"], "exact", True, None)
        device = kwargs["opts"]["params"]["device"]
        return SimpleNamespace(device_index=int(device.split(":")[1]), device_name=device), None

    monkeypatch.setattr(gpu_schedule, "acquire_gpu_session", fake_acquire)
    devices = (
        {"index": 0, "total_gb": 24.0, "free_gb": 10.0},
        {"index": 1, "total_gb": 24.0, "free_gb": 8.0},
    )
    expected = {
        "_dering_note": "dering strength 0.5 not used: exact keeps the full clamp",
        "_alias_note": "dering on a downscale can alias",
    }
    for params in ({"dering_strength": 0.5}, {"dering_strength": 0.5, "device": "cuda:1"}):
        opts = {"params": params}
        sessions, reason = gpu_schedule.acquire_gpu_sessions(
            src_h=8, src_w=8, dst_h=4, dst_w=4, opts=opts, arbiter=GpuLeaseArbiter(devices=devices)
        )
        assert reason is None and sessions
        assert {key: opts.get(key) for key in expected} == expected, params
