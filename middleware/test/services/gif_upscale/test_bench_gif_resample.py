"""The A5 GIF resample benchmark's arms, in process on a tiny GIF. Structure only, no timing claims."""

from __future__ import annotations

import json

import pytest
from middleware.benchmark import bench_gif_resample as bench
from middleware.src.services.media.gif_upscale import encode
from PIL import Image


@pytest.fixture
def tiny_gif(tmp_path):
    path = tmp_path / "bench.gif"
    bench.make_gif(path, frames=5, width=13, height=9)
    return path


def test_generated_gif_keeps_every_frame(tiny_gif) -> None:
    with Image.open(tiny_gif) as image:
        assert image.n_frames == 5
        assert image.size == (13, 9)


def test_resample_arm_reports_cold_and_warm_stage_times(tiny_gif, tmp_path) -> None:
    row = bench.run_arm("resample", tiny_gif, tmp_path, bench.build_params(device="cpu"))
    for label in ("cold", "warm"):
        run = row[label]
        assert set(run["timings"]) == {"decode", "palette", "scale", "index", "lzw"}
        assert run["path"]["kernel"] == "cpu-sgemm-opencv"
        assert run["elapsed_s"] >= 0
    assert row["peak_rss_delta_mib"] >= 0
    assert "vram_note" in row


def test_resize_arm_compares_cached_and_fresh_plans(tiny_gif, tmp_path) -> None:
    row = bench.run_arm("resize", tiny_gif, tmp_path, bench.build_params())
    assert row["frames"] == 5
    assert row["size"] == "13x9->26x18"
    assert row["scale_path"] == "cpu-sgemm-opencv"
    assert row["cached_plan_ms_per_frame"] > 0 and row["fresh_plan_ms_per_frame"] > 0


@pytest.mark.parametrize("stream", [False, True], ids=["in-memory", "stream"])
def test_cancel_arm_measures_latency_and_removes_the_partial_file(tiny_gif, tmp_path, monkeypatch, stream) -> None:
    if stream:
        monkeypatch.setattr(encode, "STREAM_RGBA_BYTES", 1)
    row = bench.run_arm("cancel", tiny_gif, tmp_path, bench.build_params(device="cpu"), cancel_after=2)
    assert row["cancelled"] is True
    assert row["latency_ms"] >= 0
    assert row["partial_removed"] is True


def test_child_mode_prints_one_json_row(tiny_gif, tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(encode, "STREAM_RGBA_BYTES", encode.STREAM_RGBA_BYTES)  # --stream sets it globally
    argv = ["--child", "resize", "--gif", str(tiny_gif), "--out-dir", str(tmp_path), "--stream"]
    assert bench.main(argv + ["--algorithm", "area", "--factor", "0.5"]) == 0
    row = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert (row["arm"], row["algorithm"], row["scale_path"]) == ("resize", "area", "area")
