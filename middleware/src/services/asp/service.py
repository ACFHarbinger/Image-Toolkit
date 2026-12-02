"""Stitch service implementation conforming to StitchServiceProtocol.

Canonical service home for Anime Stitch Pipeline (ASP) orchestration
(W0-03 Phase C, #867). Unblocks Wave 8 editor #914 E-01.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import numpy as np

from middleware.src.services.asp.commands import (
    MatchFramesCommand,
    MatchFramesResult,
    RenderCanvasCommand,
    RenderCanvasResult,
    StitchCommand,
    StitchResult,
)
from middleware.src.services.asp.handoff import hybrid_handoff_payload
from middleware.src.services.asp.protocols import StitchServiceProtocol
from middleware.src.services.base import CommandValidationError

_MATCHERS = ("auto", "phase_correlate")
# Names the stitching renderer dispatch accepts; "multiband" is its Laplacian path.
_RENDERERS = ("first", "seam", "median", "multiband")


def _elapsed(t0: float) -> float:
    return round(time.monotonic() - t0, 4)


def _affine_2x3(transform: Any) -> np.ndarray:
    matrix = np.array(transform, dtype=np.float64)
    if matrix.shape == (3, 3):
        matrix = matrix[:2]
    if matrix.shape != (2, 3) or not np.isfinite(matrix).all():
        raise ValueError(f"transform must be a finite 2x3 affine, got shape {matrix.shape}")
    return matrix


def _overlap_count(img1: np.ndarray, img2: np.ndarray, matrix: np.ndarray) -> int:
    """Pixels of ``img1`` that land inside ``img2`` under ``matrix``."""
    import cv2

    height, width = img2.shape[:2]
    footprint = np.full(img1.shape[:2], 255, dtype=np.uint8)
    warped = cv2.warpAffine(footprint, matrix, (width, height), flags=cv2.INTER_NEAREST)
    return int(np.count_nonzero(warped))


class StitchService(StitchServiceProtocol):
    """Canonical domain service for anime frame stitching and alignment."""

    def __init__(self, pipeline_factory: Any = None) -> None:
        """Initialize StitchService with optional pipeline factory or delegate."""
        self._pipeline_factory = pipeline_factory

    def _get_pipeline(self, **kwargs: Any) -> Any:
        if self._pipeline_factory is not None:
            return self._pipeline_factory(**kwargs)
        try:
            from middleware.src.stitching import AnimeStitchPipeline

            return AnimeStitchPipeline(**kwargs)
        except (ImportError, Exception):
            return None

    def stitch(self, command: StitchCommand) -> StitchResult:
        """Execute stitching pipeline across image sequence."""
        t0 = time.monotonic()
        if not command.image_paths or len(command.image_paths) < 2:
            raise CommandValidationError("Stitching requires at least two image paths", field="image_paths")

        for p in command.image_paths:
            if not os.path.isfile(p):
                return StitchResult(
                    success=False,
                    num_frames=len(command.image_paths),
                    elapsed_seconds=round(time.monotonic() - t0, 4),
                    error=f"Image file does not exist: {p}",
                )

        try:
            pipeline = self._get_pipeline(
                motion_model=command.motion_model,
                renderer=command.renderer,
                crop_output=command.crop_output,
                composite_fg=command.composite_foreground,
            )
            if pipeline is None:
                return StitchResult(
                    success=False,
                    num_frames=len(command.image_paths),
                    elapsed_seconds=round(time.monotonic() - t0, 4),
                    error="AnimeStitchPipeline backend is unavailable",
                )

            if not callable(getattr(pipeline, "run", None)):
                return StitchResult(
                    success=False,
                    num_frames=len(command.image_paths),
                    elapsed_seconds=_elapsed(t0),
                    error="ASP pipeline run operation is unavailable",
                )
            res = pipeline.run(
                list(command.image_paths),
                output_path=command.output_path,
            )
            width = getattr(res, "width", 0) if res else 0
            height = getattr(res, "height", 0) if res else 0
            metrics = getattr(res, "metrics", {}) if res else {}

            elapsed = round(time.monotonic() - t0, 4)
            return StitchResult(
                success=True,
                output_path=command.output_path,
                canvas_width=width,
                canvas_height=height,
                num_frames=len(command.image_paths),
                elapsed_seconds=elapsed,
                metrics=metrics,
                hybrid_handoff=hybrid_handoff_payload(pipeline),
            )
        except Exception as exc:
            return StitchResult(
                success=False,
                num_frames=len(command.image_paths),
                elapsed_seconds=round(time.monotonic() - t0, 4),
                error=str(exc),
            )

    def match_frames(self, command: MatchFramesCommand) -> MatchFramesResult:
        """Estimate the translation that maps frame 1 pixels onto frame 2.

        Uses ASP's phase correlation. It yields no point correspondences, so
        ``inlier_count`` is the number of frame 1 pixels that land on frame 2.
        """
        t0 = time.monotonic()
        if not os.path.isfile(command.image_path_1):
            raise CommandValidationError(
                f"First image path does not exist: {command.image_path_1}",
                field="image_path_1",
            )
        if not os.path.isfile(command.image_path_2):
            raise CommandValidationError(
                f"Second image path does not exist: {command.image_path_2}",
                field="image_path_2",
            )
        if command.matcher not in _MATCHERS:
            raise CommandValidationError(
                f"Unsupported matcher {command.matcher!r}; expected one of {_MATCHERS}",
                field="matcher",
            )

        import cv2

        images = []
        for path in (command.image_path_1, command.image_path_2):
            image = cv2.imread(path)
            if image is None:
                return MatchFramesResult(
                    success=False,
                    elapsed_seconds=_elapsed(t0),
                    error=f"Image file is unreadable: {path}",
                )
            images.append(image)
        img1, img2 = images

        try:
            from middleware.src.stitching.alignment.matching import PhaseCorrelateMatcher

            matrix, confidence = PhaseCorrelateMatcher().match(img1, img2)
            if matrix is None:
                return MatchFramesResult(
                    success=False,
                    elapsed_seconds=_elapsed(t0),
                    error="Phase correlation found no reliable alignment",
                )
            affine = _affine_2x3(matrix)
            return MatchFramesResult(
                success=True,
                inlier_count=_overlap_count(img1, img2, affine),
                transform_matrix=tuple(tuple(float(v) for v in row) for row in affine),
                confidence=float(confidence),
                elapsed_seconds=_elapsed(t0),
            )
        except Exception as exc:
            return MatchFramesResult(
                success=False,
                elapsed_seconds=_elapsed(t0),
                error=str(exc),
            )

    def render_canvas(self, command: RenderCanvasCommand) -> RenderCanvasResult:
        """Composite frames onto one canvas with ASP's renderers.

        ``transforms`` are per-frame frame-to-canvas affines; when omitted
        every frame sits at the origin.
        """
        t0 = time.monotonic()
        if not command.image_paths:
            raise CommandValidationError("Render canvas requires at least one image path", field="image_paths")
        if command.transforms and len(command.transforms) != len(command.image_paths):
            raise CommandValidationError(
                f"{len(command.transforms)} transforms for {len(command.image_paths)} images",
                field="transforms",
            )
        if command.renderer not in _RENDERERS:
            raise CommandValidationError(
                f"Unsupported renderer {command.renderer!r}; expected one of {_RENDERERS}",
                field="renderer",
            )

        for p in command.image_paths:
            if not os.path.isfile(p):
                return RenderCanvasResult(
                    success=False,
                    elapsed_seconds=_elapsed(t0),
                    error=f"Image file does not exist: {p}",
                )

        import cv2

        frames = []
        for path in command.image_paths:
            frame = cv2.imread(path)
            if frame is None:
                return RenderCanvasResult(
                    success=False,
                    elapsed_seconds=_elapsed(t0),
                    error=f"Image file is unreadable: {path}",
                )
            frames.append(frame)

        try:
            from middleware.src.stitching.alignment.canvas import _compute_canvas
            from middleware.src.stitching.rendering.rendering.dispatch import _render

            if command.transforms:
                affines = [_affine_2x3(t) for t in command.transforms]
            else:
                affines = [np.eye(2, 3, dtype=np.float64) for _ in frames]
            canvas_h, canvas_w, offset = _compute_canvas(frames, affines)
            for affine in affines:
                affine[:, 2] += np.asarray(offset, dtype=np.float64).reshape(2)
            rendered = _render(
                frames,
                affines,
                [None] * len(frames),
                int(canvas_h),
                int(canvas_w),
                renderer=command.renderer,
            )[0]
            if rendered is None or rendered.size == 0:
                return RenderCanvasResult(
                    success=False,
                    elapsed_seconds=_elapsed(t0),
                    error="Renderer produced an empty canvas",
                )

            if command.output_path:
                Path(command.output_path).parent.mkdir(parents=True, exist_ok=True)
                if not cv2.imwrite(command.output_path, rendered):
                    return RenderCanvasResult(
                        success=False,
                        elapsed_seconds=_elapsed(t0),
                        error=f"Failed to write canvas: {command.output_path}",
                    )
            height, width = rendered.shape[:2]
            return RenderCanvasResult(
                success=True,
                output_path=command.output_path,
                canvas_width=int(width),
                canvas_height=int(height),
                elapsed_seconds=_elapsed(t0),
            )
        except Exception as exc:
            return RenderCanvasResult(
                success=False,
                elapsed_seconds=_elapsed(t0),
                error=str(exc),
            )
