"""#1090: learned-proxy feasibility inputs, grouping, and fold hygiene."""

from __future__ import annotations

import json
import os
from datetime import date, datetime
from pathlib import Path

import cv2
import numpy as np
import pytest
from middleware.benchmark.asp import learned_proxy_feasibility as lpf


def _cel_image(path: Path, shift: int = 0) -> Path:
    img = np.full((120, 80, 3), 200, dtype=np.uint8)
    img[40:80] = (90, 140, 210)
    cv2.line(img, (5, 10 + shift), (75, 100), (0, 0, 0), 2)
    cv2.circle(img, (40, 60), 20 + shift, (10, 10, 10), 2)
    assert cv2.imwrite(str(path), img)
    return path


def _corpus(tmp_path: Path, n: int = 8) -> tuple[list[dict], dict[str, float], Path]:
    """``n`` cases over 4 series; episode numbers differ inside a series."""
    data_dir = tmp_path / "dump"
    rng = np.random.default_rng(0)
    rows, labels = [], {}
    for i in range(n):
        name = f"case{i:02d}"
        series = f"Show {'ABCD'[i % 4]}"
        case_dir = data_dir / name
        case_dir.mkdir(parents=True)
        (case_dir / f"{series} - {i + 1:02d} [1080p]_smart_{i}000ms.png").write_bytes(b"")
        rows.append(
            {
                "name": name,
                "used_fallback": False,
                "anime_path": f"output/{name}_anime_stitch.png",
                "metrics_asp": {f: float(rng.normal()) for f in lpf.LEGACY_FEATURES},
            }
        )
        labels[name] = float(i % 5)
    return rows, labels, data_dir


def test_fallbacks_and_unreviewed_labels_are_excluded(tmp_path):
    rows, labels, data_dir = _corpus(tmp_path)
    rows[0]["used_fallback"] = True
    labels_path = tmp_path / "labels.json"
    entries = {name: {"asp": score, "simple": 3, "reviewed": True} for name, score in labels.items()}
    entries["case01"]["reviewed"] = False
    labels_path.write_text(json.dumps(entries), encoding="utf-8")
    cases, stats = lpf.load_cases(rows, lpf.load_labels(labels_path), "legacy", data_dir=data_dir)
    names = {c["name"] for c in cases}
    assert "case00" not in names  # labeled, but a fallback: not a Raw ASP composite
    assert "case01" not in names
    assert len(cases) == 6
    assert (stats["fallback"], stats["unlabeled"]) == (1, 1)


def test_no_source_group_is_on_both_sides_of_a_fold(tmp_path):
    rows, labels, data_dir = _corpus(tmp_path)
    cases, stats = lpf.load_cases(rows, labels, "legacy", data_dir=data_dir)
    assert stats["ungrouped"] == 0
    # Episodes 01 and 05 of one series are one group.
    assert {c["group"] for c in cases} == {"Show A", "Show B", "Show C", "Show D"}
    group_of = {c["name"]: c["group"] for c in cases}
    result = lpf.leave_one_group_out(cases)
    assert result["n_groups"] == 4
    assert len(result["folds"]) == 4
    for fold in result["folds"]:
        assert {group_of[n] for n in fold["test"]} == {fold["group"]}
        assert fold["group"] not in {group_of[n] for n in fold["train"]}
        assert fold["group"] not in fold["train_groups"]
    assert sorted(n for fold in result["folds"] for n in fold["test"]) == sorted(group_of)


def test_case_without_series_name_is_its_own_group(tmp_path):
    rows, labels, _ = _corpus(tmp_path, n=4)
    cases, stats = lpf.load_cases(rows, labels, "legacy", data_dir=tmp_path / "absent")
    assert stats["ungrouped"] == 4
    assert [c["group"] for c in cases] == [c["name"] for c in cases]


def test_ridge_beats_the_mean_on_a_learnable_signal(tmp_path):
    rows, _, data_dir = _corpus(tmp_path, n=16)
    labels = {row["name"]: 2.0 + row["metrics_asp"]["sharpness"] for row in rows}
    cases, _ = lpf.load_cases(rows, labels, "legacy", data_dir=data_dir)
    result = lpf.leave_one_group_out(cases)
    assert result["model_rmse"] < 0.5 * result["baseline_rmse"]
    assert result["spearman"] > 0.8


def test_cli_resolves_paths_from_the_repo_root(tmp_path, monkeypatch, capsys):
    assert Path(lpf.__file__).resolve().parents[3] == lpf.REPO_ROOT
    assert (lpf.REPO_ROOT / "middleware" / "benchmark" / "asp").is_dir()
    assert lpf.DEFAULT_LABELS == lpf.REPO_ROOT / "data/asp/benchmarks/asp_evaluations_20260823.json"
    assert lpf.DEFAULT_LABELS.is_file()
    real = lpf.load_labels(lpf.DEFAULT_LABELS)
    names = sorted(real)[:8]
    rows, _, data_dir = _corpus(tmp_path)
    for row, name in zip(rows, names, strict=True):
        (data_dir / row["name"]).rename(data_dir / name)
        row["name"] = name
    run = tmp_path / "run.json"
    run.write_text(json.dumps({"datasets": rows}), encoding="utf-8")
    elsewhere = tmp_path / "cwd"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    rel = "data/asp/benchmarks/asp_evaluations_20260823.json"
    assert lpf.resolve_path(rel) == lpf.DEFAULT_LABELS
    assert lpf.main(["--run", str(run), "--labels", rel, "--features", "legacy", "--data-dir", str(data_dir)]) == 0
    out = capsys.readouterr().out
    assert f"labels={lpf.DEFAULT_LABELS}" in out
    assert "Loaded 8 true Raw ASP composites" in out
    # A relative path that exists under the current directory wins.
    local = elsewhere / "labels.json"
    local.write_text("{}", encoding="utf-8")
    assert lpf.resolve_path("labels.json") == Path("labels.json")


def test_run_history_directory_is_read_as_a_run(tmp_path):
    run_dir = tmp_path / "runs" / "20261201-000000"
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({"run_id": run_dir.name}), encoding="utf-8")
    for name in ("asp_test01", "asp_test02"):
        (run_dir / name).mkdir()
        (run_dir / name / "result.json").write_text(json.dumps({"name": name, "used_fallback": False}))
        _cel_image(run_dir / name / "raw_asp.png")
        _cel_image(run_dir / name / "asp.png", shift=4)
    rows = lpf.load_rows(run_dir)
    assert [row["name"] for row in rows] == ["asp_test01", "asp_test02"]
    assert lpf.raw_asp_image(rows[0]) == run_dir / "asp_test01" / "raw_asp.png"


def test_anime_features_are_recomputed_from_the_raw_png(tmp_path):
    rows, labels, data_dir = _corpus(tmp_path, n=1)
    raw = _cel_image(tmp_path / "raw_asp.png")
    published = _cel_image(tmp_path / "published.png", shift=6)
    rows[0]["raw_asp_path"] = str(raw)
    rows[0]["anime_path"] = str(published)
    assert lpf.raw_asp_image(rows[0]) == raw
    cases, stats = lpf.load_cases(rows, labels, "metrics", data_dir=data_dir)
    assert stats["recomputed"] == 1
    assert len(cases[0]["x"]) == len(lpf.LEGACY_FEATURES) + len(lpf.ANIME_FEATURES)
    expected = lpf.anime_features(raw)
    assert expected is not None
    assert cases[0]["x"][-3:] == [expected[f] for f in lpf.ANIME_FEATURES]
    dropped, stats = lpf.load_cases(rows, labels, "metrics", data_dir=data_dir, recompute=False)
    assert dropped == []
    assert stats["missing_features"] == 1


def test_images_newer_than_the_run_are_skipped(tmp_path):
    rows, labels, data_dir = _corpus(tmp_path, n=2)
    for i, row in enumerate(rows):
        row["raw_asp_path"] = str(_cel_image(tmp_path / f"{row['name']}.png", shift=i))
    for row, day in zip(rows, (date(2026, 11, 1), date(2026, 12, 1)), strict=True):
        stamp = datetime(day.year, day.month, day.day, 12).timestamp()
        os.utime(row["raw_asp_path"], (stamp, stamp))
    cases, stats = lpf.load_cases(rows, labels, "metrics", data_dir=data_dir, max_image_date=date(2026, 11, 30))
    assert [c["name"] for c in cases] == ["case00"]
    assert stats["image_too_new"] == 1


def test_pca_ridge_is_fitted_on_the_training_fold_only(monkeypatch):
    rng = np.random.default_rng(1)
    train, test = rng.normal(size=(30, 40)), rng.normal(size=(5, 40))
    y = rng.normal(size=30)
    seen: list[int] = []
    ridge = lpf.ridge_model

    def spy(tr, yy, te):
        seen.append(tr.shape[1])
        return ridge(tr, yy, te)

    monkeypatch.setattr(lpf, "ridge_model", spy)
    pred = lpf.pca_ridge_model(train, y, test)
    assert seen == [lpf.MAX_PCA_DIMS]
    # Test rows must not shape the fit: changing the others leaves row 0 alone.
    moved = test.copy()
    moved[1:] += 50.0
    assert lpf.pca_ridge_model(train, y, moved)[0] == pytest.approx(pred[0])


def test_embeddings_mode_runs_on_an_injected_embedder(tmp_path):
    rows, labels, data_dir = _corpus(tmp_path)
    for i, row in enumerate(rows[1:], start=1):
        row["raw_asp_path"] = str(_cel_image(tmp_path / f"{row['name']}.png", shift=i))
    seen: list[Path] = []

    def fake_embed(path: Path) -> np.ndarray:
        seen.append(path)
        return cv2.imread(str(path)).astype(float).mean(axis=(0, 1))

    cases, stats = lpf.load_cases(rows, labels, "embeddings", data_dir=data_dir, embed=fake_embed)
    assert stats["missing_image"] == 1  # case00 has no image on disk
    assert len(cases) == len(seen) == 7
    result = lpf.leave_one_group_out(cases, lpf.pca_ridge_model)
    assert np.isfinite(result["model_rmse"]) and np.isfinite(result["baseline_rmse"])


def test_embeddings_mode_without_cached_weights_exits_cleanly(tmp_path, monkeypatch, capsys):
    torch = pytest.importorskip("torch")
    monkeypatch.setattr(torch.hub, "get_dir", lambda: str(tmp_path / "hub"))
    with pytest.raises(RuntimeError, match="not cached"):
        lpf.dinov2_embedder()
    run = tmp_path / "run.json"
    run.write_text(json.dumps({"datasets": []}), encoding="utf-8")
    assert lpf.main(["--run", str(run), "--features", "embeddings"]) == 2
    assert "not cached" in capsys.readouterr().err


def test_spearman_matches_scipy_with_ties():
    stats = pytest.importorskip("scipy.stats")
    a = [1.0, 2.0, 2.0, 3.0, 5.0, 5.0, 4.0]
    b = [2.0, 1.0, 3.0, 3.0, 4.0, 6.0, 5.0]
    assert lpf.spearman(a, b) == pytest.approx(stats.spearmanr(a, b).statistic)


@pytest.mark.slow
def test_dinov2_embedder_on_cached_weights(tmp_path):
    torch = pytest.importorskip("torch")
    hub = Path(torch.hub.get_dir())
    if (
        not (hub / "facebookresearch_dinov2_main" / "hubconf.py").is_file()
        or not (hub / "checkpoints" / "dinov2_vits14_pretrain.pth").is_file()
    ):
        pytest.skip("DINOv2 ViT-S/14 not cached")
    embed = lpf.dinov2_embedder()
    vec = embed(_cel_image(tmp_path / "pano.png"))
    assert vec is not None and vec.shape == (384,)
    assert np.isfinite(vec).all()
    assert embed(tmp_path / "missing.png") is None
