"""Reduced-pass palette (#1165). Default off; color error is measured, not assumed away."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from middleware.src.services.media.gif_upscale import encode, pipeline
from middleware.src.services.media.gif_upscale.base import AlgorithmError, ResampleCancelled
from middleware.src.services.media.gif_upscale.io import decode_gif
from middleware.src.services.media.gif_upscale.pipeline import resample_gif
from middleware.src.services.media.gif_upscale.reduced_palette import FIRST_K, reduced_palette_mode, sample_indexes
from PIL import Image

# Lanczos of a ramp invents colors the unscaled palette never saw. The dering
# clamp is not a hull either; this bound is the measured gap on the synthetic
# ramp below, not a claim that every clip stays this close.
_RAMP_MEAN_MAX = 12.0


def test_unknown_reduced_palette_is_refused() -> None:
    with pytest.raises(AlgorithmError, match="reduced_palette"):
        reduced_palette_mode({"reduced_palette": "hull"})


def test_sample_indexes_match_the_stride_and_stop_at_first_k() -> None:
    assert sample_indexes(80, "unscaled") == set(range(0, 80, 5))
    assert sample_indexes(80, "first_k") == set(range(FIRST_K))
    assert sample_indexes(3, "first_k") == {0, 1, 2}
    with pytest.raises(AlgorithmError):
        sample_indexes(4, "source")


def test_default_off_omits_the_path_key(tmp_path: Path) -> None:
    source = tmp_path / "flat.gif"
    _solid_gif(source, [(255, 0, 0), (255, 0, 0)])
    result = _run(source, tmp_path / "off.gif", {})
    assert "reduced_palette" not in result["path"]
    assert "reduced=" not in result["message"]


@pytest.mark.parametrize("mode", ["unscaled", "first_k", "source"])
def test_finish_message_names_the_reduced_path(tmp_path: Path, mode: str) -> None:
    source = tmp_path / "flat.gif"
    _solid_gif(source, [(255, 0, 0), (0, 180, 0)])
    result = _run(source, tmp_path / f"{mode}.gif", {"reduced_palette": mode})
    assert result["path"]["reduced_palette"] == mode
    assert f"reduced={mode}" in result["message"]
    assert result["encoder"] == "temporal"


def test_duplicate_frames_stay_stable_and_flat_colors_match_the_scaled_palette(tmp_path: Path) -> None:
    source = tmp_path / "flat.gif"
    _identical_frames(source, (220, 30, 40))
    off = decode_gif(str(_run(source, tmp_path / "off.gif", {})["output"]))
    reduced = decode_gif(str(_run(source, tmp_path / "unscaled.gif", {"reduced_palette": "unscaled"})["output"]))
    assert len(reduced.frames) == len(off.frames)
    if len(reduced.frames) > 1:
        assert np.array_equal(reduced.frames[0], reduced.frames[1])
    mean, worst = _visible_error(off.frames, reduced.frames)
    assert mean == 0.0 and worst == 0.0


def test_first_k_drops_a_color_that_appears_later_and_source_keeps_it(tmp_path: Path) -> None:
    source = tmp_path / "late.gif"
    _palette_gif(source, FIRST_K + 6)
    off = decode_gif(str(_run(source, tmp_path / "off.gif", {})["output"]))
    early = decode_gif(str(_run(source, tmp_path / "early.gif", {"reduced_palette": "first_k"})["output"]))
    kept = decode_gif(str(_run(source, tmp_path / "source.gif", {"reduced_palette": "source"})["output"]))
    assert _near(off.frames[-1], (0, 200, 0))
    assert _near(kept.frames[-1], (0, 200, 0))
    assert not _near(early.frames[-1], (0, 200, 0))
    assert _near(early.frames[0], (220, 20, 20))


def test_unscaled_ramp_color_error_is_reported_against_the_scaled_palette(tmp_path: Path) -> None:
    source = tmp_path / "ramp.gif"
    _ramp_gif(source)
    off = decode_gif(str(_run(source, tmp_path / "off.gif", {"algorithm": "lanczos"})["output"]))
    reduced = decode_gif(
        str(_run(source, tmp_path / "unscaled.gif", {"algorithm": "lanczos", "reduced_palette": "unscaled"})["output"])
    )
    mean, worst = _visible_error(off.frames, reduced.frames)
    print(f"unscaled vs scaled-palette lanczos ramp: mean {mean:.2f}/255, max {worst:.1f}/255")
    assert mean <= _RAMP_MEAN_MAX
    assert len(reduced.frames) == len(off.frames)


def test_first_k_stream_stops_the_sample_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "long.gif"
    _solid_gif(source, [(20, 20, 20)] * 80)
    seen = _count_decoded_frames(monkeypatch)
    monkeypatch.setattr(encode, "STREAM_RGBA_BYTES", 1)
    result = _run(source, tmp_path / "out.gif", {"reduced_palette": "first_k"})
    assert result["path"]["reduced_palette"] == "first_k"
    # Sample pass stops at frame 64, then the write pass reads all 80.
    assert seen[0] == FIRST_K + 80


def test_cancel_during_the_sample_pass_removes_the_partial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "long.gif"
    _solid_gif(source, [(20, 20, 20)] * 8)
    monkeypatch.setattr(encode, "STREAM_RGBA_BYTES", 1)
    partial = tmp_path / "partial.gif"

    def progress(stage: str, done: int, total: int) -> None:
        del total
        if stage == "decode" and done >= 1:
            raise ResampleCancelled

    with pytest.raises(ResampleCancelled):
        resample_gif(
            str(source),
            str(partial),
            {"algorithm": "nearest", "factor": 2, "reduced_palette": "first_k", "progress": progress},
        )
    assert not partial.exists()


def test_a_non_temporal_encoder_is_named_instead_of_used(tmp_path: Path) -> None:
    source = tmp_path / "flat.gif"
    _solid_gif(source, [(255, 0, 0), (0, 0, 255)])
    result = _run(source, tmp_path / "out.gif", {"reduced_palette": "unscaled", "encoder": "gifski"})
    assert result["encoder"] == "temporal"
    assert any("gifski not used" in note for note in result["notes"])


def test_resample_refuses_an_unknown_reduced_palette(tmp_path: Path) -> None:
    source = tmp_path / "flat.gif"
    _solid_gif(source, [(255, 0, 0)])
    result = resample_gif(str(source), str(tmp_path / "out.gif"), {"algorithm": "nearest", "reduced_palette": "hull"})
    assert result["success"] is False
    assert "reduced_palette" in result["message"]


def _run(source: Path, output: Path, params: dict) -> dict:
    merged = {"algorithm": "nearest", "factor": 2}
    merged.update(params)
    result = resample_gif(str(source), str(output), merged)
    assert result["success"] is True, result["message"]
    result["output"] = output
    return result


def _count_decoded_frames(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    seen = [0]
    real = pipeline.iter_gif_frames

    def wrapped(path: str):
        for item in real(path):
            seen[0] += 1
            yield item

    monkeypatch.setattr(pipeline, "iter_gif_frames", wrapped)
    return seen


def _solid_gif(path: Path, colors: list[tuple[int, int, int]]) -> None:
    frames = []
    for index, color in enumerate(colors):
        frame = Image.new("RGB", (4, 4), color)
        # Pillow drops identical frames on save, so one corner differs by a step it still rounds over.
        shifted = (color[0], color[1], min(255, color[2] + (index % 5)))
        frame.putpixel((0, 0), shifted)
        frames.append(frame)
    frames[0].save(
        path, format="GIF", save_all=True, append_images=frames[1:], duration=40, loop=0, disposal=2, optimize=False
    )
    for frame in frames:
        frame.close()


def _identical_frames(path: Path, color: tuple[int, int, int]) -> None:
    """Two copies of one index. Pillow's saver would have collapsed them."""
    from middleware.src.services.media.gif_upscale.encode import IndexedGifWriter

    palette = np.array([[0, 0, 0], list(color)], dtype=np.float32)
    index = np.ones((4, 4), dtype=np.uint8)
    writer = IndexedGifWriter(str(path), 4, 4, palette, 0, transparent=False)
    try:
        writer.add_frame(index, 40)
        writer.add_frame(index, 50)
    finally:
        writer.close()


def _palette_gif(path: Path, count: int) -> None:
    """Red, then green. A one-step corner keeps Pillow from merging the run."""
    frames = []
    for index in range(count):
        base = (220, 20, 20) if index < count - 6 else (0, 200, 0)
        frame = Image.new("RGB", (4, 4), base)
        frame.putpixel((0, 0), (base[0], base[1], min(255, base[2] + (index % 5))))
        frames.append(frame)
    frames[0].save(
        path, format="GIF", save_all=True, append_images=frames[1:], duration=20, loop=0, disposal=2, optimize=False
    )
    for frame in frames:
        frame.close()


def _ramp_gif(path: Path) -> None:
    frames = []
    for _index in range(2):
        row = np.linspace(0, 255, 24, dtype=np.uint8)
        image = np.broadcast_to(row, (8, 24)).copy()
        rgb = np.stack([image, np.full_like(image, 40), np.full_like(image, 180)], axis=2)
        frames.append(Image.fromarray(rgb, "RGB"))
    frames[0].save(path, format="GIF", save_all=True, append_images=frames[1:], duration=40, loop=0, disposal=2)
    for frame in frames:
        frame.close()


def _visible_error(reference: list[np.ndarray], actual: list[np.ndarray]) -> tuple[float, float]:
    pieces = []
    for ref, got in zip(reference, actual, strict=True):
        mask = ref[:, :, 3] >= 128
        pieces.append(np.abs(ref[:, :, :3][mask].astype(np.int16) - got[:, :, :3][mask].astype(np.int16)))
    error = np.concatenate([piece.reshape(-1) for piece in pieces])
    return float(error.mean()), float(error.max())


def _near(frame: np.ndarray, color: tuple[int, int, int]) -> bool:
    rgb = frame[:, :, :3][frame[:, :, 3] >= 128].astype(np.int16)
    return bool(np.max(np.abs(rgb - np.array(color, dtype=np.int16))) <= 8)
