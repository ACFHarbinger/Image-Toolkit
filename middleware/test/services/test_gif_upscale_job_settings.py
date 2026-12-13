"""GIF upscale mode and advanced switches as settings (C1, #1159)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from middleware.src.services.media.gif_upscale import encode, pipeline
from middleware.src.services.media.gif_upscale import job_settings as js
from middleware.src.services.media.gif_upscale.base import AlgorithmError
from middleware.src.services.media.gif_upscale.pipeline import _palette_mode, resample_gif
from middleware.src.settings.keys import definition_for
from PIL import Image


class Store:
    def __init__(self, **values: object) -> None:
        self.values = {f"gif_upscale.{key}": value for key, value in values.items()}

    def get(self, key: str, default: object = None) -> object:
        return self.values.get(key, default)


def test_every_key_is_registered_with_the_documented_default() -> None:
    defaults = {
        js.MODE_KEY: "balanced",
        js.WORKERS_KEY: 1,
        js.VRAM_CAP_KEY: 0.0,
        js.DEVICES_KEY: [],
        js.PALETTE_MODE_KEY: "mediancut",
        js.REDUCED_PALETTE_KEY: "off",
        js.ENCODER_KEY: "temporal",
        js.DERING_STRENGTH_KEY: 1.0,
        js.NO_GPU_THRESHOLD_KEY: 120,
        js.NO_GPU_PROMPT_KEY: True,
    }
    for key, default in defaults.items():
        definition = definition_for(key)
        assert definition is not None, key
        assert definition.default == default


def test_defaults_fill_an_empty_request() -> None:
    out = js.with_job_settings({}, Store())
    assert out == {
        "quality": "balanced",
        "workers": 1,
        "palette_mode": "mediancut",
        "reduced_palette": "off",
        "encoder": "temporal",
        "dering_strength": 1.0,
        "temporal": "off",
    }


def test_settings_fill_the_keys_the_request_left_out() -> None:
    store = Store(
        mode="fast",
        workers=4,
        vram_cap_gb=6,
        devices=[1],
        palette_mode="libimagequant",
        encoder="gifski",
        dering_strength=0.5,
    )
    out = js.with_job_settings({}, store)
    assert out["encoder"] == "gifski"
    assert out["quality"] == "fast"
    assert out["workers"] == 4
    assert out["vram_cap_gb"] == 6.0
    assert out["allow_devices"] == [1]
    assert out["palette_mode"] == "libimagequant"
    assert out["dering_strength"] == 0.5


def test_a_request_key_always_wins() -> None:
    store = Store(mode="fast", workers=4, devices=[1])
    out = js.with_job_settings({"quality": "exact", "workers": 2, "allow_devices": [0]}, store)
    assert (out["quality"], out["workers"], out["allow_devices"]) == ("exact", 2, [0])


def test_the_input_is_not_mutated() -> None:
    params = {"algorithm": "lanczos"}
    js.with_job_settings(params, Store(workers=3))
    assert params == {"algorithm": "lanczos"}


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("mode", "turbo"),
        ("workers", 0),
        ("workers", "x"),
        ("vram_cap_gb", -1),
        ("palette_mode", "kmeans"),
        ("reduced_palette", "hull"),
        ("encoder", "ffmpeg"),
        ("dering_strength", 2),
        ("devices", ["a"]),
    ],
)
def test_an_invalid_stored_value_falls_back_to_the_default(key: str, bad: object) -> None:
    out = js.with_job_settings({}, Store(**{key: bad}))
    assert out["quality"] == "balanced"
    assert out["workers"] == 1
    assert out["palette_mode"] == "mediancut"
    assert out["reduced_palette"] == "off"
    assert out["encoder"] == "temporal"
    assert out["dering_strength"] == 1.0
    assert "allow_devices" not in out
    assert "vram_cap_gb" not in out


def test_a_failing_store_gives_defaults() -> None:
    class Broken:
        def get(self, key: str, default: object = None) -> object:
            raise OSError("disk")

    assert js.with_job_settings({}, Broken())["workers"] == 1


def test_no_gpu_window_settings() -> None:
    assert js.no_gpu_threshold_s(Store()) == 120
    assert js.no_gpu_prompt_enabled(Store()) is True
    assert js.no_gpu_threshold_s(Store(no_gpu_threshold_s=300)) == 300
    assert js.no_gpu_prompt_enabled(Store(no_gpu_prompt=False)) is False
    assert js.no_gpu_threshold_s(Store(no_gpu_threshold_s=0)) == 120


def test_palette_mode_in_the_pipeline() -> None:
    assert _palette_mode({}) == "mediancut"
    assert _palette_mode({"palette_mode": "LibImageQuant"}) == "libimagequant"
    with pytest.raises(AlgorithmError):
        _palette_mode({"palette_mode": "kmeans"})


def _clip(path: Path, frames: int = 2) -> None:
    images = [Image.new("RGB", (4, 2), (255, 0, 0) if index % 2 == 0 else (0, 0, 255)) for index in range(frames)]
    images[0].save(path, format="GIF", save_all=True, append_images=images[1:], duration=40, loop=0)
    for image in images:
        image.close()


def _use_store(monkeypatch, store: Store) -> None:
    monkeypatch.setattr(pipeline, "with_job_settings", lambda params: js.with_job_settings(params, store))


def _spy_palette(monkeypatch) -> list[str]:
    methods: list[str] = []

    def shared_palette(frames, colors, method):
        del frames
        methods.append(method)
        return np.linspace(0, 255, colors * 3, dtype=np.float32).reshape(colors, 3)

    monkeypatch.setattr(encode, "_shared_palette", shared_palette)
    return methods


@pytest.mark.parametrize("mode", ["mediancut", "libimagequant"])
def test_stored_palette_mode_reaches_the_in_memory_writer(tmp_path, monkeypatch, mode: str) -> None:
    """#1159: a short clip used to take median cut whatever the setting said."""
    source = tmp_path / "clip.gif"
    _clip(source)
    _use_store(monkeypatch, Store(palette_mode=mode))
    methods = _spy_palette(monkeypatch)
    result = resample_gif(str(source), str(tmp_path / "out.gif"), {"algorithm": "nearest", "factor": 2})
    assert result["success"] is True, result["message"]
    assert methods == [mode]
    assert result["encoder"] == "temporal"
    assert result["path"]["palette_mode"] == mode
    assert f"palette={mode}" in result["message"]


def test_missing_libimagequant_fails_instead_of_using_median_cut(tmp_path) -> None:
    from PIL import features

    if features.check_feature("libimagequant"):
        pytest.skip("this Pillow has libimagequant")
    source = tmp_path / "clip.gif"
    output = tmp_path / "out.gif"
    _clip(source)
    result = resample_gif(str(source), str(output), {"algorithm": "nearest", "palette_mode": "libimagequant"})
    assert result["success"] is False
    assert "libimagequant" in result["message"]
    assert not output.exists()


def _fake_gifski(monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(args, check, capture_output):
        del check, capture_output
        calls.append(list(args))
        Path(args[args.index("-o") + 1]).write_bytes(b"GIF89a")

    monkeypatch.setattr(encode.shutil, "which", lambda _name: "/usr/bin/gifski")
    monkeypatch.setattr(encode.subprocess, "run", run)
    return calls


def test_stored_encoder_reaches_encode_gif(tmp_path, monkeypatch) -> None:
    """#1125: gifski was unreachable from the app because nothing filled ``encoder``."""
    source = tmp_path / "clip.gif"
    _clip(source)
    _use_store(monkeypatch, Store(encoder="gifski"))
    calls = _fake_gifski(monkeypatch)
    result = resample_gif(str(source), str(tmp_path / "out.gif"), {"algorithm": "nearest", "factor": 2})
    assert result["success"] is True, result["message"]
    assert len(calls) == 1 and "--fps" in calls[0]
    assert result["encoder"] == "gifski"
    assert "palette=gifski" in result["message"]
    assert result["timings"]["lzw"] > 0


def test_gifski_fallback_keeps_the_palette_mode(tmp_path, monkeypatch) -> None:
    """Uneven delays send gifski back to the temporal writer, which must keep ``palette_mode``."""
    _fake_gifski(monkeypatch)
    methods = _spy_palette(monkeypatch)
    frames = [np.zeros((2, 2, 4), dtype=np.uint8), np.full((2, 2, 4), 255, dtype=np.uint8)]
    ran = encode.encode_gif(
        str(tmp_path / "varied.gif"), frames, [40, 80], 0, encoder="gifski", palette_mode="libimagequant"
    )
    assert ran == "temporal"
    assert methods == ["libimagequant"]
    with pytest.raises(AlgorithmError):
        encode.encode_gif(str(tmp_path / "bad.gif"), frames, [40, 40], 0, palette_mode="kmeans")


def test_stored_gifski_fallback_is_named_in_the_finish_message(tmp_path, monkeypatch) -> None:
    """#1125: uneven delays used to drop gifski with only palette=mediancut to show for it."""
    source = tmp_path / "varied.gif"
    images = [Image.new("RGB", (4, 2), color) for color in ((255, 0, 0), (0, 0, 255))]
    images[0].save(source, format="GIF", save_all=True, append_images=images[1:], duration=[40, 80], loop=0)
    _use_store(monkeypatch, Store(encoder="gifski"))
    calls = _fake_gifski(monkeypatch)
    result = resample_gif(str(source), str(tmp_path / "out.gif"), {"algorithm": "nearest", "factor": 2})
    assert result["success"] is True, result["message"]
    assert calls == []
    note = "encoder gifski fell back to the temporal writer: the frame delays do not fit one gifski fps"
    assert result["notes"] == [note]
    assert f"note={note}" in result["message"]


def test_auto_encoder_names_each_fallback(tmp_path, monkeypatch) -> None:
    frames = [np.zeros((2, 2, 4), dtype=np.uint8), np.full((2, 2, 4), 255, dtype=np.uint8)]
    methods = _spy_palette(monkeypatch)

    def encode_auto(name: str, durations: list[int]) -> tuple[str, list[str]]:
        notes: list[str] = []
        ran = encode.encode_gif(str(tmp_path / name), frames, durations, 0, encoder="auto", notes=notes)
        return ran, notes

    monkeypatch.setattr(encode.shutil, "which", lambda _name: None)
    assert encode_auto("none.gif", [40, 40]) == (
        "temporal",
        ["encoder auto fell back to the temporal writer: gifski is not installed"],
    )
    _fake_gifski(monkeypatch)
    assert encode_auto("even.gif", [40, 40]) == ("gifski", [])
    uneven = "the frame delays do not fit one gifski fps"
    assert encode_auto("uneven.gif", [40, 80]) == (
        "libimagequant",
        [f"encoder auto fell back to libimagequant: {uneven}"],
    )
    assert methods == ["mediancut", "libimagequant"]

    def no_libimagequant(frames, colors, method):
        if method == "libimagequant":
            raise AlgorithmError("libimagequant is not available in this Pillow build.")
        return np.linspace(0, 255, colors * 3, dtype=np.float32).reshape(colors, 3)

    monkeypatch.setattr(encode, "_shared_palette", no_libimagequant)
    assert encode_auto("plain.gif", [40, 80]) == (
        "temporal",
        [f"encoder auto fell back to the temporal writer: {uneven}; libimagequant is not available"],
    )


def test_streamed_clip_says_the_encoder_setting_was_not_used(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(encode, "STREAM_RGBA_BYTES", 1)
    source = tmp_path / "clip.gif"
    _clip(source)
    _use_store(monkeypatch, Store(encoder="gifski"))
    calls = _fake_gifski(monkeypatch)
    result = resample_gif(str(source), str(tmp_path / "out.gif"), {"algorithm": "lanczos", "factor": 2})
    assert result["success"] is True, result["message"]
    assert calls == []
    assert "note=encoder gifski not used: long clips stream through the temporal writer" in result["message"]
    default = resample_gif(str(source), str(tmp_path / "plain.gif"), {"algorithm": "lanczos", "encoder": "temporal"})
    assert "note=" not in default["message"]
