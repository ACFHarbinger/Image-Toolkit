"""Content auto-detection and the default backend table (G4-1, #1143)."""

from __future__ import annotations

import dataclasses

import numpy as np
import pytest
from middleware.src.services.media.gif_upscale import auto, pipeline
from middleware.src.services.media.gif_upscale.base import AlgorithmError, RegisteredAlgorithm
from middleware.src.services.media.gif_upscale.registry import get_algorithm
from PIL import Image, ImageDraw


def _pixel_frame(seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    tiles = rng.integers(0, 256, size=(8, 8, 3), dtype=np.uint8)
    rgb = np.kron(tiles, np.ones((4, 4, 1), dtype=np.uint8))
    return np.dstack([rgb, np.full(rgb.shape[:2], 255, dtype=np.uint8)])


def _flat_frame(offset: int = 0) -> np.ndarray:
    """Cel shading with anti-aliased outlines. Hard-edged few-color art is the native pixel case."""
    k = 4
    image = Image.new("RGB", (63 * k, 45 * k), (240, 220, 200))
    draw = ImageDraw.Draw(image)
    line = {"outline": (20, 20, 20), "width": k}
    draw.ellipse(((5 + offset) * k, 5 * k, (30 + offset) * k, 37 * k), fill=(250, 180, 60), **line)
    draw.rectangle((35 * k, (12 + offset) * k, 57 * k, 40 * k), fill=(90, 140, 230), **line)
    draw.polygon([(10 * k, 40 * k), (25 * k, 30 * k), (40 * k, 43 * k)], fill=(120, 200, 110), outline=(20, 20, 20))
    return np.asarray(image.resize((63, 45), Image.LANCZOS).convert("RGBA")).copy()


def _native_sprite(offset: int = 0) -> np.ndarray:
    """A 1x sprite: flat fills, a hard outline, transparent background."""
    image = Image.new("RGBA", (24, 24), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((3 + offset, 3, 20, 20), fill=(220, 60, 60, 255), outline=(30, 20, 20, 255))
    draw.rectangle((8, 8 + offset, 12, 12), fill=(250, 200, 200, 255))
    return np.asarray(image).copy()


def _random_palette_sprite(seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    palette = rng.integers(0, 256, size=(8, 3)).astype(np.uint8)
    rgb = palette[rng.integers(0, 8, size=(24, 24))]
    return np.dstack([rgb, np.full((24, 24), 255, dtype=np.uint8)])


def _photo_frame(seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    height, width = 45, 63
    yy, xx = np.mgrid[0:height, 0:width]
    smooth = 128 + 60 * np.sin(xx / 7.0) * np.cos(yy / 9.0)
    rgb = np.dstack([smooth, smooth * 0.9 + 10, 255 - smooth]) + rng.normal(0, 8, (height, width, 3))
    rgb = np.clip(np.rint(rgb), 0, 255).astype(np.uint8)
    return np.dstack([rgb, np.full((height, width), 255, dtype=np.uint8)])


def test_classify_pixel_anime_and_photo() -> None:
    assert auto.classify([_pixel_frame(i) for i in range(3)]) == "pixel"
    assert auto.classify([_flat_frame(i) for i in range(3)]) == "anime"
    assert auto.classify([_photo_frame(i) for i in range(3)]) == "photo"
    # float 0..1 frames, as the pipeline holds them, classify the same way
    assert auto.classify([_flat_frame().astype(np.float32) / 255.0]) == "anime"


def test_native_1x_sprites_classify_as_pixel() -> None:
    assert auto.classify([_native_sprite(i) for i in range(3)]) == "pixel"
    assert auto.classify([_random_palette_sprite(i) for i in range(3)]) == "pixel"


def test_dithered_few_color_photo_stays_photo() -> None:
    dithered = Image.fromarray(_photo_frame()[:, :, :3]).quantize(32, dither=Image.Dither.FLOYDSTEINBERG)
    assert auto.classify([np.asarray(dithered.convert("RGBA")).copy()]) == "photo"


@pytest.mark.parametrize("gpu", [False, True])
def test_native_sprite_upscale_picks_a_pixel_scaler(gpu: bool) -> None:
    pick = auto.recommend([_native_sprite()], 48, 48, gpu=gpu)
    assert pick.content == "pixel"
    assert pick.algorithm_id == "xbrz"


def test_classify_ignores_transparent_pixels() -> None:
    frame = _flat_frame()
    noisy = _photo_frame(3)
    frame[:, :20] = noisy[:, :20]
    frame[:, :20, 3] = 0  # noise hidden under transparency must not make it a photo
    assert auto.classify([frame]) == "anime"


def test_classify_needs_frames() -> None:
    with pytest.raises(AlgorithmError):
        auto.classify([])


@pytest.mark.parametrize(
    ("factor", "expected"),
    # xBRZ covers 2x to 6x, so integer nearest only takes over past 6x.
    [(2, "xbrz"), (3, "xbrz"), (4, "xbrz"), (6, "xbrz"), (7, "integer-nearest"), (1.5, "nearest"), (0.5, "nearest")],
)
def test_pixel_recommendations_follow_the_scale(factor: float, expected: str) -> None:
    frame = _pixel_frame()
    size = round(32 * factor)
    pick = auto.recommend([frame], size, size, gpu=False)
    assert pick.content == "pixel"
    assert pick.algorithm_id == expected
    assert expected in pick.reason


def test_cpu_anime_and_photo_picks() -> None:
    assert auto.recommend([_flat_frame()], 126, 90, gpu=False).algorithm_id == "anime4k"
    assert auto.recommend([_photo_frame()], 126, 90, gpu=False).algorithm_id == "lanczos3-dering"
    down = auto.recommend([_photo_frame()], 31, 22, gpu=False)
    assert down.algorithm_id == "linear-light"
    assert down.reason.startswith("photo downscale on cpu")


def _fake_lookup(monkeypatch, unavailable: dict[str, str]) -> None:
    def lookup(algorithm_id: str) -> RegisteredAlgorithm:
        registered = get_algorithm(algorithm_id)
        if algorithm_id not in unavailable:
            if registered.spec.needs_gpu:  # pretend cached weights so GPU rows are deterministic
                spec = dataclasses.replace(registered.spec, available=lambda: (True, ""))
                return RegisteredAlgorithm(spec, registered.upscale)
            return registered
        why = unavailable[algorithm_id]
        spec = dataclasses.replace(registered.spec, available=lambda: (False, why))
        return RegisteredAlgorithm(spec, registered.upscale)

    monkeypatch.setattr(auto, "_lookup", lookup)


def test_gpu_rows_prefer_neural_and_fall_back_in_order(monkeypatch) -> None:
    _fake_lookup(monkeypatch, {})
    assert auto.recommend([_flat_frame()], 252, 180, gpu=True).algorithm_id == "realesrgan-animevideov3"
    _fake_lookup(monkeypatch, {"realesrgan-animevideov3": "weights missing"})
    pick = auto.recommend([_flat_frame()], 252, 180, gpu=True)
    assert pick.algorithm_id == "realesrgan-anime-6b"
    assert "realesrgan-animevideov3: weights missing" in pick.reason
    # 2x rules out the 4x-only models by scale, not availability.
    two = auto.recommend([_flat_frame()], 126, 90, gpu=True)
    assert two.algorithm_id == "anime4k"
    assert "realesrgan-anime-6b: scale" in two.reason
    photo = auto.recommend([_photo_frame()], 126, 90, gpu=True)
    assert photo.algorithm_id == "realesrgan-x2plus"


def test_no_gpu_and_stream_skip_gpu_backends(monkeypatch) -> None:
    _fake_lookup(monkeypatch, {})
    cpu = auto.recommend([_photo_frame()], 252, 180, gpu=False)
    assert cpu.algorithm_id == "lanczos3-dering"
    streamed = auto.recommend([_photo_frame()], 252, 180, gpu=True, stream=True)
    assert streamed.algorithm_id == "lanczos3-dering"
    assert "long clips stream on CPU" in streamed.reason


def test_unavailable_cpu_backend_falls_to_the_next_named_one(monkeypatch) -> None:
    _fake_lookup(monkeypatch, {"anime4k": "broken build"})
    pick = auto.recommend([_flat_frame()], 126, 90, gpu=False)
    assert pick.algorithm_id == "lanczos3-dering"
    assert "anime4k: broken build" in pick.reason


def test_nothing_available_names_every_candidate(monkeypatch) -> None:
    _fake_lookup(monkeypatch, {"anime4k": "a", "lanczos3-dering": "b"})
    with pytest.raises(AlgorithmError) as caught:
        auto.recommend([_flat_frame()], 126, 90, gpu=False)
    message = str(caught.value)
    assert "anime4k: a" in message and "lanczos3-dering: b" in message
    assert "lanczos:" not in message.replace("lanczos3-dering", "")


def test_every_table_row_ends_in_a_cpu_backend_for_any_scale() -> None:
    for key, ids in auto.RECOMMENDATIONS.items():
        last = get_algorithm(ids[-1]).spec
        assert not last.needs_gpu, key
        assert not last.supports_scale, key
        if key[1] == "down":
            assert last.supports_downscale, key


def _write_gif(path, frames: list[np.ndarray]) -> None:
    images = [Image.fromarray(frame[:, :, :3], "RGB") for frame in frames]
    images[0].save(path, save_all=True, append_images=images[1:], duration=60, loop=0)


@pytest.fixture
def no_gpu(monkeypatch):
    monkeypatch.setattr(auto, "_gpu_present", lambda _params=None: False)


def test_resample_gif_auto_resolves_and_reports(tmp_path, no_gpu) -> None:
    source = tmp_path / "sprite.gif"
    _write_gif(source, [_pixel_frame(i) for i in range(3)])
    params = {"algorithm": "auto", "mode": "factor", "factor": 2, "workers": 1}
    result = pipeline.resample_gif(str(source), str(tmp_path / "out.gif"), params)
    assert result["success"], result
    assert result["path"]["kernel"] == "xbrz"
    assert result["path"]["auto"].startswith("pixel upscale on cpu -> xbrz")
    assert "auto=pixel upscale on cpu -> xbrz" in result["message"]


def test_resample_gif_auto_on_the_stream_path(tmp_path, monkeypatch, no_gpu) -> None:
    source = tmp_path / "flat.gif"
    _write_gif(source, [_flat_frame(i) for i in range(3)])
    monkeypatch.setattr(pipeline, "_needs_stream", lambda *_args: True)
    params = {"algorithm": "auto", "mode": "factor", "factor": 2, "workers": 1}
    result = pipeline.resample_gif(str(source), str(tmp_path / "out.gif"), params)
    assert result["success"], result
    assert result["path"]["auto"].startswith("anime upscale on cpu -> anime4k")


def test_resample_still_auto(tmp_path, no_gpu) -> None:
    source = tmp_path / "photo.png"
    Image.fromarray(_photo_frame(), "RGBA").save(source)
    result = pipeline.resample_still(str(source), str(tmp_path / "out.png"), {"algorithm": "AUTO", "factor": 2})
    assert result["success"], result
    assert result["auto"].startswith("photo upscale on cpu -> lanczos3-dering")
    assert "auto=photo upscale" in result["message"]
    with Image.open(tmp_path / "out.png") as image:
        assert image.size == (126, 90)


def test_scale_frames_resolves_auto_from_its_own_frames(no_gpu) -> None:
    frames = [_pixel_frame().astype(np.float32) / 255.0]
    scaled, width, height, algorithm_id, _opts = pipeline._scale_frames(
        frames, {"algorithm": "auto", "factor": 3}, "still"
    )
    assert (width, height, algorithm_id) == (96, 96, "xbrz")
    assert scaled[0].shape == (96, 96, 4)


def test_estimate_times_the_resolved_backend(tmp_path, no_gpu) -> None:
    from middleware.src.services.media.gif_upscale.estimate import estimate_gif_job

    source = tmp_path / "flat.gif"
    _write_gif(source, [_flat_frame(i) for i in range(2)])

    class Store:
        def get(self, _key, default=None):
            return default

    estimate = estimate_gif_job(
        str(source),
        {"algorithm": "auto", "mode": "factor", "factor": 2, "workers": 1},
        device_probe=lambda: (False, "cpu"),
        scratch_dir=tmp_path,
        settings_service=Store(),
    )
    assert estimate.total_s > 0
