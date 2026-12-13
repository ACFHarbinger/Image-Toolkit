"""Concurrent range extractions keep their own frames (2026-11-10).

Workers on the same video shared ``{video}_tmp_%05d.png`` in the output
dir, so one renamed the other's frames with its own timestamps.
"""

from __future__ import annotations

import multiprocessing
import re
import shutil
import subprocess

import numpy as np
import pytest
from gui.src.helpers.core._queue_extraction_process import run_extraction_in_process
from PIL import Image

FPS, N, STEP = 24, 72, 3

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


@pytest.fixture
def clip(tmp_path):
    """Lossless clip whose frame i is uniform gray STEP*i."""
    src = tmp_path / "src"
    src.mkdir()
    for i in range(N):
        Image.fromarray(np.full((360, 640, 3), STEP * i, np.uint8)).save(src / f"{i:04d}.png")
    out = tmp_path / "ep.mkv"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS), "-i",
         str(src / "%04d.png"), "-c:v", "ffv1", "-pix_fmt", "bgr0", str(out)],
        check=True,
    )
    return out


def _cfg(video, out_dir, a, b, smart):
    return {"type": "range", "video_path": str(video), "start_ms": a, "end_ms": b,
            "output_dir": str(out_dir), "smart_extract": smart,
            "smart_method": "none"}  # no decimation: every frame kept


@pytest.mark.parametrize("smart", [False, True])
def test_parallel_ranges_name_frames_by_their_own_time(clip, tmp_path, smart):
    out = tmp_path / "out"
    out.mkdir()
    ranges = [(k * 250, k * 250 + 250) for k in range(12)]
    # spawn processes like QueueExecutionWorker: the in-process ffmpeg spawn
    # guard doesn't serialize across them, so their ffmpeg runs overlap.
    with multiprocessing.get_context("spawn").Pool(len(ranges)) as pool:
        results = pool.map(run_extraction_in_process, [_cfg(clip, out, *r, smart) for r in ranges])
    saved = [p for r in results for p in r["saved_files"]]
    assert all(r["status"] == "success" for r in results), results
    assert [len(r["saved_files"]) for r in results] == [FPS // 4] * len(ranges)  # 250 ms each
    assert not [f for f in out.iterdir() if "_tmp_" in f.name or f.is_dir()]
    for p in saved:
        ms = int(re.search(r"_(\d+)ms", p).group(1))
        idx = round(np.asarray(Image.open(p).convert("RGB")).mean() / STEP)
        assert abs(idx - ms * FPS / 1000) <= 1, (p, idx)
