"""GIF SR evaluation harness (#1126). Synthetic data only; no corpus run."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
from tools.eval.gif_sr.__main__ import main
from tools.eval.gif_sr.corpus import build_synthetic_corpus, gif_properties
from tools.eval.gif_sr.metrics import psnr, ssim, temporal_warping_error
from tools.eval.gif_sr.niqe import niqe
from tools.eval.gif_sr.perceptual import dists_distance, lpips_distance
from tools.eval.gif_sr.report import render_html
from tools.eval.gif_sr.score import score_corpus


def _reading(case: dict[str, object], name: str) -> dict[str, object]:
    metrics = case["metrics"]
    assert isinstance(metrics, list)
    for item in metrics:
        assert isinstance(item, dict)
        if item["name"] == name:
            return item
    raise AssertionError(name)


def test_psnr_and_ssim_on_a_known_pair() -> None:
    image = np.zeros((16, 16, 3), dtype=np.uint8)
    image[..., 0] = 255
    assert math.isinf(psnr(image, image))
    assert ssim(image, image) == pytest.approx(1.0)
    other = image.copy()
    other[..., 1] = 255
    assert 0.0 < psnr(image, other) < 40.0
    assert ssim(image, other) < 0.99


def test_warping_error_is_zero_on_a_held_clip_and_higher_when_frames_disagree() -> None:
    frame = np.full((48, 48, 3), 90, dtype=np.uint8)
    frame[10:30, 10:30] = (240, 20, 20)
    held = temporal_warping_error([frame, frame.copy(), frame.copy()])
    other = np.full_like(frame, 10)
    other[..., 2] = 250
    disagree = temporal_warping_error([frame, other, frame])
    assert held < 1.0
    assert disagree > held + 10.0


def test_niqe_rates_noise_worse_than_a_smooth_gradient() -> None:
    gradient = np.linspace(20, 200, 96, dtype=np.float64)
    smooth = np.broadcast_to(gradient, (96, 96)).copy()
    noise = np.random.default_rng(1).integers(0, 256, size=(96, 96))
    assert niqe(noise) > niqe(smooth) + 0.2


def test_lpips_and_dists_are_zero_on_identical_features() -> None:
    feat = np.random.default_rng(2).normal(size=(1, 4, 8, 8))
    weights = [np.ones(4)]
    assert lpips_distance([feat], [feat], weights) == pytest.approx(0.0)
    changed = feat + 1.0
    assert lpips_distance([feat], [changed], weights) > 0.0
    alpha = [0.5]
    beta = [0.5]
    assert dists_distance([feat], [feat], alpha, beta) == pytest.approx(0.0, abs=1e-6)
    assert dists_distance([feat], [changed], alpha, beta) > 0.0


def test_build_and_score_synthetic_corpus(tmp_path: Path) -> None:
    corpus = build_synthetic_corpus(tmp_path / "gif_sr_corpus", seed=3)
    report = score_corpus(corpus, tmp_path / "report.html")
    raw_cases = report["cases"]
    assert isinstance(raw_cases, list)
    cases = {str(case["id"]): case for case in raw_cases if isinstance(case, dict)}
    identity = _reading(cases["identity"], "psnr")
    gradient = _reading(cases["gradient"], "psnr")
    assert identity["available"] is True and identity["reason"] == "identical"
    assert gradient["available"] is True and gradient["reason"] != "identical"
    assert gradient["value"] is not None and 10.0 < float(gradient["value"]) < 50.0
    assert _reading(cases["identity"], "ssim")["value"] == pytest.approx(1.0)
    held = _reading(cases["identity"], "temporal_warping_error")["value"]
    flicker = _reading(cases["flicker"], "temporal_warping_error")["value"]
    assert held is not None and flicker is not None and float(flicker) > float(held) + 5.0
    niqe_out = _reading(cases["gradient"], "niqe")
    niqe_ref = _reading(cases["gradient"], "niqe_reference")
    assert niqe_out["available"] and niqe_ref["available"]
    assert float(niqe_out["value"]) > float(niqe_ref["value"])
    for name in ("lpips", "dists", "musiq"):
        reading = _reading(cases["gradient"], name)
        assert reading["available"] is False
        assert "not cached" in str(reading["reason"])
    gifs = report["gifs"]
    assert isinstance(gifs, list) and gifs and all(item["ok"] for item in gifs)
    html = (tmp_path / "report.html").read_text(encoding="utf-8")
    assert "gradient" in html and "not cached" in html
    assert (tmp_path / "report.json").is_file()
    stored = gif_properties(corpus / "gifs" / "variable_duration.gif")
    assert stored["frames"] == 3
    assert stored["durations_ms"] == [40, 80, 160]
    assert stored["size"] == [15, 17]


def test_report_escapes_case_ids(tmp_path: Path) -> None:
    render_html(
        {
            "corpus": tmp_path,
            "cases": [{"id": "<script>", "metrics": [], "reference_png": "", "restored_png": ""}],
            "gifs": [],
        },
        tmp_path / "sheet.html",
    )
    text = (tmp_path / "sheet.html").read_text(encoding="utf-8")
    assert "<script>" not in text
    assert "&lt;script&gt;" in text


def test_corpus_output_inside_the_repo_is_refused() -> None:
    repo = Path(__file__).resolve().parents[3]
    with pytest.raises(ValueError, match="inside the repo"):
        build_synthetic_corpus(repo / "tools" / "eval" / "gif_sr" / "corpus_out")


def test_cli_build_and_score(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    report = tmp_path / "out.html"
    assert main(["build", "-o", str(corpus), "--seed", "1"]) == 0
    assert main(["score", "-c", str(corpus), "-r", str(report)]) == 0
    assert report.is_file()


def test_calibration_files_score_identical_images_as_zero(tmp_path: Path) -> None:
    torch = pytest.importorskip("torch")
    pytest.importorskip("torchvision")
    from tools.eval.gif_sr.perceptual import ALEX_CHANNELS, VGG_SLICES, dists_reading, lpips_reading
    from torchvision import models

    image = np.full((32, 32, 3), 80, dtype=np.uint8)
    torch.save(models.alexnet(weights=None).state_dict(), tmp_path / "alexnet.pth")
    torch.save(models.vgg16(weights=None).state_dict(), tmp_path / "vgg16.pth")
    np.savez(
        tmp_path / "lpips_alex_lin.npz", **{f"w{i}": np.ones(channels) for i, channels in enumerate(ALEX_CHANNELS)}
    )
    layer_count = len(VGG_SLICES)
    np.savez(
        tmp_path / "dists_alpha_beta.npz",
        alpha=np.full(layer_count, 0.5 / layer_count),
        beta=np.full(layer_count, 0.5 / layer_count),
    )
    lpips = lpips_reading(image, image, tmp_path)
    dists = dists_reading(image, image, tmp_path)
    assert lpips.available, lpips.reason
    assert dists.available, dists.reason
    assert lpips.value == pytest.approx(0.0, abs=1e-6)
    assert dists.value == pytest.approx(0.0, abs=1e-5)


def test_musiq_checkpoint_roundtrip(tmp_path: Path) -> None:
    torch = pytest.importorskip("torch")
    from tools.eval.gif_sr.perceptual import TinyMusiq, musiq_score, save_musiq_checkpoint

    model = TinyMusiq(patch=8, dim=16, scales=(1.0,), layers=1, heads=4)
    path = tmp_path / "musiq.pt"
    save_musiq_checkpoint(path, model)
    image = np.full((16, 16, 3), 40, dtype=np.uint8)
    first = musiq_score(image, path)
    second = musiq_score(image, path)
    assert math.isfinite(first)
    assert first == pytest.approx(second)
    weight = getattr(getattr(model, "embed", None), "weight", None)
    assert weight is not None and torch.is_tensor(weight)
