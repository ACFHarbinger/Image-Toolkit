"""OpenCV stitcher canvas-size guard (2026-11-08)."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from middleware.src.core.image import _engines
from middleware.src.core.image._engines import _check_opencv_canvas, _opencv_canvas_size

H, W, STEP = 270, 480, 60


def _strip(n: int) -> list[np.ndarray]:
    rng = np.random.default_rng(3)
    big = rng.integers(0, 255, (H + STEP * n, W, 3), dtype=np.uint8)
    big = cv2.GaussianBlur(big, (0, 0), 2.0)
    big = cv2.normalize(big, None, 0, 255, cv2.NORM_MINMAX)
    return [big[k * STEP : k * STEP + H].copy() for k in range(n)]


def test_estimate_matches_the_composite():
    cv2.ocl.setUseOpenCL(False)
    imgs = _strip(5)
    s = cv2.Stitcher_create(1)
    assert s.estimateTransform(imgs) == cv2.Stitcher_OK
    size = _opencv_canvas_size(s, imgs, 1)
    status, pano = s.composePanorama()
    assert status == cv2.Stitcher_OK
    assert size is not None
    assert abs(size[0] - pano.shape[1]) <= 2 and abs(size[1] - pano.shape[0]) <= 2


def test_oversized_canvas_fails_fast(monkeypatch):
    import psutil

    class _Mem:
        available = 2**30

    monkeypatch.setattr(psutil, "virtual_memory", lambda: _Mem)
    with pytest.raises(RuntimeError, match="SCANS mode"):
        _check_opencv_canvas((200_000, 25_000), 0)
    _check_opencv_canvas((1000, 1000), 0)  # 40 MB fits
    _check_opencv_canvas(None, 0)


def test_merge_refuses_before_composing(monkeypatch, tmp_path):
    paths = []
    for i, im in enumerate(_strip(4)):
        p = tmp_path / f"f{i}.png"
        cv2.imwrite(str(p), im)
        paths.append(str(p))
    monkeypatch.setattr(_engines, "_opencv_canvas_size", lambda *a: (10**6, 10**6))
    with pytest.raises(RuntimeError, match="estimated canvas"):
        _engines._EngineMixin._merge_images_opencv(paths, str(tmp_path / "o.png"), 1)
    assert not (tmp_path / "o.png").exists()
