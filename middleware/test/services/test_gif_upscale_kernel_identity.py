"""The GIF path writes exactly what the chosen kernel computes (#1124, #1126).

A one-pixel checkerboard is where smoothing, a palette drift or a silent swap to
Lanczos shows up at once; the solid-colour GIF tests cannot see any of them.
"""

from __future__ import annotations

import numpy as np
import pytest
from middleware.src.services.media.gif_upscale.io import decode_gif
from middleware.src.services.media.gif_upscale.registry import get_algorithm
from middleware.src.services.media.subtabs import resample
from PIL import Image


def _checkerboards(path) -> None:
    rows, cols = np.mgrid[0:8, 0:8]
    odd = ((rows + cols) % 2 == 1)[:, :, None]
    # Distinct colour pairs keep the two frames apart after an area average.
    black_white = np.where(odd, np.uint8([255, 255, 255]), np.uint8([0, 0, 0])).astype(np.uint8)
    red_blue = np.where(odd, np.uint8([255, 0, 0]), np.uint8([0, 0, 255])).astype(np.uint8)
    images = [Image.fromarray(black_white), Image.fromarray(red_blue)]
    images[0].save(path, format="GIF", save_all=True, append_images=images[1:], duration=[40, 70], loop=0)
    for image in images:
        image.close()


@pytest.mark.parametrize(
    ("algorithm_id", "factor"),
    [("nearest", 0.25), ("nearest", 2), ("integer-nearest", 2), ("scale2x", 2), ("area", 0.25)],
)
def test_gif_output_equals_the_backend_kernel(tmp_path, algorithm_id: str, factor: float) -> None:
    source = tmp_path / "board.gif"
    output = tmp_path / "out.gif"
    _checkerboards(source)
    clip = decode_gif(str(source))
    result = resample(
        {
            "input_path": str(source),
            "output_path": str(output),
            "mode": "factor",
            "factor": factor,
            "algorithm": algorithm_id,
        }
    )
    assert result["success"] is True, result["message"]
    width, height = round(8 * factor), round(8 * factor)
    assert (result["width"], result["height"]) == (width, height)

    frames = [frame.astype(np.float32) / 255.0 for frame in clip.frames]
    direct = get_algorithm(algorithm_id).upscale(frames, float(factor), {"size": (width, height), "params": {}})
    expected = [np.clip(np.rint(frame * 255.0), 0, 255).astype(np.uint8) for frame in direct]
    written = decode_gif(str(output))
    assert written.durations == [40, 70]
    assert written.loop == 0
    assert len(written.frames) == len(expected) == 2
    for got, want, original in zip(written.frames, expected, clip.frames, strict=True):
        np.testing.assert_array_equal(got, want)
        with Image.fromarray(original, "RGBA") as image, image.resize((width, height), Image.LANCZOS) as lanczos:
            assert not np.array_equal(got, np.asarray(lanczos))
