"""Intra-file progress for one GIF resample."""

from __future__ import annotations

import numpy as np
import pytest
from middleware.src.services.media.gif_upscale.base import ResampleCancelled
from middleware.src.services.media.gif_upscale.pipeline import resample_gif
from PIL import Image


def _animated(path, frames: int = 2) -> None:
    images = []
    for index in range(frames):
        color = (255, 0, 0) if index % 2 == 0 else (0, 0, 255)
        images.append(Image.new("RGB", (4, 2), color))
    images[0].save(
        path,
        format="GIF",
        save_all=True,
        append_images=images[1:],
        duration=40,
        loop=0,
    )
    for image in images:
        image.close()


def test_lanczos_gif_reports_decode_scale_and_encode(tmp_path) -> None:
    # The palette LUT is process-global. A hit from an earlier test makes this
    # stage shorter than 0.5 ms, and the message then rounds a real index to 0.000s.
    from middleware.src.services.media.gif_upscale.palette_index import _BAYER_CACHE, _LUT_CACHE

    _LUT_CACHE.clear()
    _BAYER_CACHE.clear()
    source = tmp_path / "clip.gif"
    output = tmp_path / "out.gif"
    _animated(source)
    events: list[tuple[str, int, int]] = []

    def progress(stage: str, done: int, total: int) -> None:
        events.append((stage, done, total))

    result = resample_gif(
        str(source),
        str(output),
        {"algorithm": "lanczos", "mode": "factor", "factor": 2, "progress": progress},
    )
    assert result["success"] is True
    stages = [stage for stage, _done, _total in events]
    assert "decode" in stages
    assert "encode" in stages
    assert "scale_encode" not in stages
    assert stages.count("scale") > 1
    assert stages.index("decode") < stages.index("scale") < stages.index("encode")
    palette_at = stages.index("palette")
    assert "scale" not in stages[palette_at:] and "encode" in stages[palette_at:]
    assert ("decode", 0, 1) in events and ("decode", 1, 1) in events
    assert ("palette", 0, 1) in events
    assert all(total == 2 for _stage, _done, total in events if _stage == "scale")
    assert set(result["timings"]) == {"decode", "palette", "scale", "index", "lzw"}
    # #1148: the in-memory writer splits its time instead of booking it all as lzw.
    assert result["timings"]["palette"] > 0
    assert result["timings"]["index"] > 0
    assert result["timings"]["lzw"] > 0
    assert result["path"] == {
        "device": "cpu",
        "kernel": "lanczos",
        "palette_mode": "mediancut",
        "delta_mode": "off",
    }
    assert result["encoder"] == "temporal"
    assert "palette=mediancut" in result["message"]
    assert "index 0.000s" not in result["message"]
    assert result["message"].startswith(f"Wrote 8x4 {output} ")


class _IdentitySession:
    """A leased card that returns frames unchanged (factor 1) and indexes everything to 0."""

    device_index = 0
    device_name = "cuda:0"
    batch_size = 4

    def scale_batch_uint8(self, frames):
        return [np.asarray(frame, dtype=np.uint8) for frame in frames]

    def index_batch_uint8(self, frames):
        return np.zeros((len(frames), *np.asarray(frames[0]).shape[:2]), dtype=np.uint8)

    def prepare_palette(self, palette, transparent: bool, dither: str, quality: str) -> None:
        del palette, transparent, dither, quality

    def release_cached_memory(self) -> None:
        pass

    def close(self) -> None:
        pass


def test_in_memory_gpu_path_names_the_palette_mode(tmp_path, monkeypatch) -> None:
    from middleware.src.services.media.gif_upscale import gpu_schedule
    from middleware.src.services.media.gif_upscale.io import GifClip
    from middleware.src.services.media.gif_upscale.pipeline import _resample_gif_in_memory_gpu, _stage_timings

    monkeypatch.setattr(gpu_schedule, "acquire_gpu_sessions", lambda **_kwargs: ([_IdentitySession()], None))
    clip = GifClip([np.full((2, 2, 4), 255, dtype=np.uint8) for _ in range(3)], [40] * 3, 0)
    output = tmp_path / "gpu.gif"
    events: list[tuple[str, int, int]] = []
    params = {"algorithm": "lanczos3-dering", "encoder": "temporal", "factor": 1, "workers": 1}

    def progress(stage: str, done: int, total: int) -> None:
        events.append((stage, done, total))

    result = _resample_gif_in_memory_gpu(clip, str(output), params, _stage_timings(), progress)
    assert result is not None and result["success"] is True
    assert result["path"]["palette_mode"] == "mediancut"
    assert "palette=mediancut" in result["message"]
    assert "palette=temporal" not in result["message"]
    assert ("palette", 0, 1) in events


def test_subtabs_resample_prints_progress_on_stderr(tmp_path, capsys) -> None:
    from middleware.src.services.media.subtabs import resample

    source = tmp_path / "clip.gif"
    output = tmp_path / "out.gif"
    _animated(source)
    result = resample(
        {
            "input_path": str(source),
            "output_path": str(output),
            "mode": "factor",
            "factor": 1,
            "algorithm": "lanczos",
        }
    )
    assert result["success"] is True
    lines = [line for line in capsys.readouterr().err.splitlines() if line.startswith("IT_PROGRESS\t")]
    stages = {line.split("\t")[1] for line in lines}
    assert {"decode", "scale", "encode"} <= stages
    assert sum(1 for line in lines if line.startswith("IT_PROGRESS\tscale\t")) > 1


def test_stream_path_reports_scale_encode_timings_and_cancel(tmp_path, monkeypatch) -> None:
    from middleware.src.services.media.gif_upscale import encode

    monkeypatch.setattr(encode, "STREAM_RGBA_BYTES", 1)
    source = tmp_path / "clip.gif"
    output = tmp_path / "out.gif"
    _animated(source)
    events: list[tuple[str, int, int]] = []

    def progress(stage: str, done: int, total: int) -> None:
        events.append((stage, done, total))

    result = resample_gif(
        str(source),
        str(output),
        {"algorithm": "lanczos", "mode": "factor", "factor": 2, "progress": progress},
    )
    assert result["success"] is True
    assert output.exists()
    assert set(result["timings"]) == {"decode", "palette", "scale", "index", "lzw"}
    assert all(isinstance(result["timings"][key], float) for key in result["timings"])
    assert result["timings"]["scale"] > 0
    assert result["timings"]["index"] > 0
    assert result["timings"]["lzw"] > 0
    assert result["path"]["palette_mode"] == "mediancut"
    assert result["path"]["delta_mode"] == "off"
    assert result["path"]["device"] == "cpu"
    scale_encode = [event for event in events if event[0] == "scale_encode"]
    assert scale_encode
    assert all(total == 2 for _stage, _done, total in scale_encode)
    assert ("scale_encode", 2, 2) in events
    assert "scale" not in {stage for stage, _done, _total in events}
    assert result["message"].startswith(f"Wrote 8x4 {output} ")
    assert "palette=mediancut" in result["message"]

    partial = tmp_path / "partial.gif"

    def cancel_progress(stage: str, done: int, total: int) -> None:
        del total
        if stage == "scale_encode" and done >= 1:
            raise ResampleCancelled

    with pytest.raises(ResampleCancelled):
        resample_gif(
            str(source),
            str(partial),
            {"algorithm": "lanczos", "mode": "factor", "factor": 2, "progress": cancel_progress},
        )
    assert not partial.exists()
