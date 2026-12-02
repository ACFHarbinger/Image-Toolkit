"""Scale-aware overlap tiling and its out-of-memory backoff (#1124)."""

from __future__ import annotations

import numpy as np
import pytest
from middleware.src.services.media.gif_upscale.registry import get_algorithm
from middleware.src.services.media.gif_upscale.tiling import process_tiled


def _rgba(height: int, width: int, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    frame = rng.random((height, width, 4), dtype=np.float32)
    frame[:, :, 3] = rng.uniform(0.2, 1.0, (height, width)).astype(np.float32)
    return frame


def _nearest(scale: int):
    def upscale(tile: np.ndarray) -> np.ndarray:
        return np.repeat(np.repeat(tile, scale, axis=0), scale, axis=1)

    return upscale


@pytest.mark.parametrize("scale", [2, 3])
def test_tiled_catmull_rom_matches_the_untiled_frame(scale: int) -> None:
    upscale = get_algorithm("catmull-rom").upscale
    shapes: list[tuple[int, int]] = []

    def one_tile(tile: np.ndarray) -> np.ndarray:
        shapes.append(tile.shape[:2])
        height, width = tile.shape[:2]
        return upscale([tile], float(scale), {"size": (width * scale, height * scale)})[0]

    frame = _rgba(37, 29)
    whole = one_tile(frame)
    shapes.clear()
    tiled = process_tiled(frame, one_tile, scale=scale, tile=16, overlap=8)
    assert tiled.shape == whole.shape == (37 * scale, 29 * scale, 4)
    assert len(shapes) > 4
    assert all(shape == (16, 16) for shape in shapes)
    np.testing.assert_allclose(tiled, whole, atol=1e-5)


def test_tiles_cross_fade_instead_of_cutting() -> None:
    # Each tile is a flat value. A hard cut would jump from one to the next in one pixel.
    calls: list[int] = []

    def flat(tile: np.ndarray) -> np.ndarray:
        calls.append(len(calls))
        return np.full((tile.shape[0] * 2, tile.shape[1] * 2, 1), float(len(calls)), dtype=np.float32)

    result = process_tiled(np.zeros((16, 40, 1), dtype=np.float32), flat, scale=2, tile=16, overlap=8)
    row = result[0, :, 0]
    assert len(calls) == 4
    assert np.all(np.diff(row) >= 0)
    assert np.max(np.diff(row)) < 0.2
    assert row[0] == 1.0 and row[-1] == 4.0


def test_output_channels_and_dtype_come_from_the_function() -> None:
    frame = (np.arange(10 * 12 * 4) % 251).astype(np.uint8).reshape(10, 12, 4)

    def rgb_nearest(tile: np.ndarray) -> np.ndarray:
        return _nearest(2)(tile)[:, :, :3]

    result = process_tiled(frame, rgb_nearest, scale=2, tile=6, overlap=2)
    assert result.dtype == np.uint8
    np.testing.assert_array_equal(result, rgb_nearest(frame))


def test_cuda_out_of_memory_shrinks_the_tile() -> None:
    torch = pytest.importorskip("torch")
    widths: list[int] = []

    def gpu(tile: np.ndarray) -> np.ndarray:
        widths.append(tile.shape[1])
        if tile.shape[1] > 16:
            raise torch.OutOfMemoryError("CUDA out of memory. Tried to allocate 2.00 GiB")
        return _nearest(4)(tile)

    frame = _rgba(40, 50)
    result = process_tiled(frame, gpu, scale=4, tile=64, overlap=8, min_tile=8)
    np.testing.assert_allclose(result, _nearest(4)(frame), atol=1e-6)
    assert widths[0] == 50
    assert max(widths[1:]) <= 32
    assert min(widths) <= 16


def test_out_of_memory_runtime_error_shrinks_the_tile() -> None:
    widths: list[int] = []

    def old_torch(tile: np.ndarray) -> np.ndarray:
        widths.append(tile.shape[1])
        if tile.shape[1] > 8:
            raise RuntimeError("CUDA out of memory. Tried to allocate 20.00 MiB")
        return _nearest(2)(tile)

    frame = _rgba(12, 20)
    result = process_tiled(frame, old_torch, scale=2, tile=32, overlap=4, min_tile=4)
    np.testing.assert_allclose(result, _nearest(2)(frame), atol=1e-6)
    assert min(widths) <= 8


def test_out_of_memory_at_the_smallest_tile_is_raised() -> None:
    def always(tile: np.ndarray) -> np.ndarray:
        raise MemoryError("no room")

    with pytest.raises(MemoryError):
        process_tiled(_rgba(20, 20), always, scale=2, tile=16, overlap=4, min_tile=8)


def test_other_errors_are_not_retried() -> None:
    calls: list[int] = []

    def broken(tile: np.ndarray) -> np.ndarray:
        calls.append(1)
        raise RuntimeError("weights do not match the network")

    with pytest.raises(RuntimeError, match="do not match"):
        process_tiled(_rgba(20, 20), broken, scale=2, tile=64, overlap=4)
    assert len(calls) == 1


def test_wrong_output_size_and_fractional_scale_are_errors() -> None:
    frame = _rgba(10, 10)
    with pytest.raises(ValueError, match="not 20x20"):
        process_tiled(frame, lambda tile: tile, scale=2)
    with pytest.raises(ValueError, match="integer scale"):
        process_tiled(frame, _nearest(2), scale=1.5)
