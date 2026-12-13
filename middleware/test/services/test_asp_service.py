"""Unit tests for the Anime Stitch Pipeline (ASP) service (W0-03 Phase C, #867)."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from unittest.mock import MagicMock

import cv2
import numpy as np
import pytest
from middleware.src.services.asp import (
    MatchFramesCommand,
    RenderCanvasCommand,
    StitchCommand,
    StitchResult,
    StitchService,
    StitchServiceProtocol,
)
from middleware.src.services.base import CommandValidationError
from PIL import Image


def _create_sample_frame(path: Path, color: tuple[int, int, int] = (100, 150, 200)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (64, 64), color)
    img.save(path)
    return str(path)


def test_asp_protocol_conformance() -> None:
    service = StitchService()
    assert isinstance(service, StitchServiceProtocol)


def test_asp_command_immutability() -> None:
    cmd = StitchCommand(image_paths=("/a.png", "/b.png"))
    with pytest.raises(dataclasses.FrozenInstanceError):
        cmd.image_paths = ("/c.png",)  # type: ignore[misc]

    res = StitchResult(success=True)
    with pytest.raises(dataclasses.FrozenInstanceError):
        res.success = False  # type: ignore[misc]


def test_stitch_validation_minimum_frames() -> None:
    service = StitchService()
    with pytest.raises(CommandValidationError) as exc_info:
        service.stitch(StitchCommand(image_paths=("/a.png",)))
    assert "at least two image paths" in str(exc_info.value)


def test_stitch_missing_files(tmp_path: Path) -> None:
    service = StitchService()
    p1 = str(tmp_path / "missing1.png")
    p2 = str(tmp_path / "missing2.png")
    result = service.stitch(StitchCommand(image_paths=(p1, p2)))
    assert result.success is False
    assert "does not exist" in (result.error or "")


def test_stitch_mock_pipeline_execution(tmp_path: Path) -> None:
    f1 = _create_sample_frame(tmp_path / "frame1.png")
    f2 = _create_sample_frame(tmp_path / "frame2.png")
    out = str(tmp_path / "stitched.png")

    mock_run_result = MagicMock(width=1920, height=2000, metrics={"alignment_score": 0.98})
    mock_pipeline = MagicMock()
    mock_pipeline.run.return_value = mock_run_result

    service = StitchService(pipeline_factory=lambda **kwargs: mock_pipeline)
    result = service.stitch(StitchCommand(image_paths=(f1, f2), output_path=out))

    assert result.success is True
    assert result.canvas_width == 1920
    assert result.canvas_height == 2000
    assert result.num_frames == 2
    assert result.metrics.get("alignment_score") == 0.98
    assert result.elapsed_seconds >= 0.0


def test_match_frames_validation(tmp_path: Path) -> None:
    service = StitchService()
    with pytest.raises(CommandValidationError):
        service.match_frames(MatchFramesCommand(image_path_1="/nonexistent1.png", image_path_2="/nonexistent2.png"))


def _scene(height: int = 240, width: int = 120) -> np.ndarray:
    """Flat-colour blocks on a light ground: enough structure to correlate."""
    rng = np.random.default_rng(7)
    scene = np.full((height, width, 3), 230, dtype=np.uint8)
    for _ in range(40):
        x, y = int(rng.integers(0, width - 10)), int(rng.integers(0, height - 10))
        w, h = int(rng.integers(5, 30)), int(rng.integers(5, 30))
        colour = tuple(int(v) for v in rng.integers(0, 200, 3))
        cv2.rectangle(scene, (x, y), (x + w, y + h), colour, -1)
    return scene


def _write(path: Path, image: np.ndarray) -> str:
    assert cv2.imwrite(str(path), image)
    return str(path)


def test_match_frames_recovers_the_shift(tmp_path: Path) -> None:
    scene = _scene()
    f1 = _write(tmp_path / "f1.png", scene[0:200])
    f2 = _write(tmp_path / "f2.png", scene[40:240])
    result = StitchService().match_frames(MatchFramesCommand(image_path_1=f1, image_path_2=f2))

    assert result.success is True, result.error
    (a, b, tx), (c, d, ty) = result.transform_matrix
    assert (a, b, c, d) == (1.0, 0.0, 0.0, 1.0)
    # Frame 1 row 40 is frame 2 row 0.
    assert tx == pytest.approx(0.0, abs=0.5)
    assert ty == pytest.approx(-40.0, abs=0.5)
    assert result.inlier_count == 120 * 160
    assert 0.0 < result.confidence <= 1.0


def test_match_frames_reports_failure_on_featureless_frames(tmp_path: Path) -> None:
    f1 = _create_sample_frame(tmp_path / "f1.png")
    f2 = _create_sample_frame(tmp_path / "f2.png")
    result = StitchService().match_frames(MatchFramesCommand(image_path_1=f1, image_path_2=f2))
    assert result.success is False
    assert result.transform_matrix is None
    assert result.inlier_count == 0


def test_match_frames_unreadable_file(tmp_path: Path) -> None:
    empty = tmp_path / "empty.png"
    empty.write_bytes(b"")
    other = _create_sample_frame(tmp_path / "other.png")
    result = StitchService().match_frames(MatchFramesCommand(image_path_1=str(empty), image_path_2=other))
    assert result.success is False
    assert "unreadable" in (result.error or "")


def test_match_frames_rejects_unknown_matcher(tmp_path: Path) -> None:
    f1 = _create_sample_frame(tmp_path / "f1.png")
    f2 = _create_sample_frame(tmp_path / "f2.png")
    with pytest.raises(CommandValidationError):
        StitchService().match_frames(MatchFramesCommand(image_path_1=f1, image_path_2=f2, matcher="sift"))


def test_render_canvas_validation() -> None:
    service = StitchService()
    with pytest.raises(CommandValidationError):
        service.render_canvas(RenderCanvasCommand(image_paths=()))


def test_render_canvas_execution(tmp_path: Path) -> None:
    f1 = _create_sample_frame(tmp_path / "rf1.png")
    f2 = _create_sample_frame(tmp_path / "rf2.png")
    out = str(tmp_path / "canvas.png")
    service = StitchService()
    result = service.render_canvas(RenderCanvasCommand(image_paths=(f1, f2), output_path=out))
    assert result.success is True, result.error
    assert result.output_path == out
    with Image.open(out) as image:
        assert image.size == (64, 64)
    assert (result.canvas_width, result.canvas_height) == (64, 64)


@pytest.mark.parametrize("renderer", ["first", "seam", "median", "multiband"])
def test_render_canvas_places_frames_by_transform(tmp_path: Path, renderer: str) -> None:
    scene = _scene()
    f1 = _write(tmp_path / "f1.png", scene[0:200])
    f2 = _write(tmp_path / "f2.png", scene[40:240])
    out = tmp_path / "canvas.png"
    transforms = (((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)), ((1.0, 0.0, 0.0), (0.0, 1.0, 40.0)))
    result = StitchService().render_canvas(
        RenderCanvasCommand(
            image_paths=(f1, f2),
            transforms=transforms,
            renderer=renderer,
            output_path=str(out),
        )
    )
    assert result.success is True, result.error
    assert (result.canvas_width, result.canvas_height) == (120, 240)
    canvas = cv2.imread(str(out))
    assert canvas.shape == (240, 120, 3)
    # Seam blending may soften the cut; every renderer must rebuild the scene.
    assert np.abs(canvas.astype(int) - scene.astype(int)).mean() < 5.0


def test_render_canvas_rejects_mismatched_transforms(tmp_path: Path) -> None:
    f1 = _create_sample_frame(tmp_path / "f1.png")
    f2 = _create_sample_frame(tmp_path / "f2.png")
    with pytest.raises(CommandValidationError):
        StitchService().render_canvas(
            RenderCanvasCommand(image_paths=(f1, f2), transforms=(((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),))
        )


def test_render_canvas_rejects_unknown_renderer(tmp_path: Path) -> None:
    f1 = _create_sample_frame(tmp_path / "f1.png")
    with pytest.raises(CommandValidationError):
        StitchService().render_canvas(RenderCanvasCommand(image_paths=(f1,), renderer="poisson"))


def test_stitch_requires_a_runnable_pipeline(tmp_path: Path) -> None:
    first = _create_sample_frame(tmp_path / "first.png")
    second = _create_sample_frame(tmp_path / "second.png")
    service = StitchService(pipeline_factory=lambda **kwargs: object())
    result = service.stitch(StitchCommand(image_paths=(first, second)))
    assert result.success is False
    assert "run operation is unavailable" in (result.error or "")
