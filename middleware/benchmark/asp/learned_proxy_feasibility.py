"""M2.5b learned human-coherence proxy: feasibility spike (#1090, roadmap §5 M2.5).

Non-gating diagnostic. It reports whether a proxy is worth building at the
current corpus size: a leave-one-source-group-out ridge regression against a
constant training-fold mean, on true Raw ASP composites only. A
``used_fallback`` row would label a SCANS image as ASP, so it is excluded.
Labels are the reviewed human ASP coherence scores (0-4) of ``--labels``,
joined by case name.

``--features``:

``metrics``     the 9 ``metrics_asp`` signals of the 2026-08-20 spike plus the
                M2.5a anime metrics (``anime_metrics.py``). The bench does not
                emit the latter; they are recomputed from each case's Raw ASP
                PNG unless ``--no-recompute``.
``legacy``      the 9 signals only, as in the 2026-08-20 verdict.
``embeddings``  frozen DINOv2 ViT-S/14 CLS embedding of the Raw ASP PNG on
                CPU. Standardisation and PCA (<= 8 dims) are fitted inside
                each training fold. Uses the local torch hub cache only.

Groups are the series parsed from the dataset's frame names
(``<series> - <episode> [...]`` under ``--data-dir``), so near-duplicate
frames of one series never sit on both sides of a split. ``anime_path`` alone
is an output name (``<case>_anime_stitch.png``) and groups nothing. A case
without a parsable name is its own group; the report counts those.

Usage, from the repo root::

    python middleware/benchmark/asp/learned_proxy_feasibility.py \\
        --run ~/Downloads/Data/Tests/asp-benchmark/runs/<run id> \\
        [--labels data/asp/benchmarks/asp_evaluations_20260823.json] \\
        [--features metrics|legacy|embeddings]

``--run`` is a bench result JSON (a ``datasets`` or ``results`` list) or a
``run_history.py`` run directory. A relative path is tried from the current
directory, then from the repo root. A run directory archives its own
images. A bench JSON points at live outputs that later runs overwrite, so
pass ``--max-image-date`` with one. The script prints a report and writes
nothing.
"""

from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import os
import re
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_LABELS = REPO_ROOT / "data" / "asp" / "benchmarks" / "asp_evaluations_20260823.json"
_ANIME_METRICS_PY = REPO_ROOT / "middleware" / "src" / "stitching" / "core" / "pipeline" / "anime_metrics.py"

# Raw-ASP-side signals the bench already writes to metrics_asp.
LEGACY_FEATURES: tuple[str, ...] = (
    "sharpness",
    "coverage",
    "seam_gradient",
    "color_entropy",
    "edge_energy_score",
    "ghosting_siqe",
    "seam_coherence",
    "seam_visibility",
    "strip_banding_score",
)
# M2.5a; the 2026-08-20 verdict names these as its revisit trigger.
ANIME_FEATURES: tuple[str, ...] = (
    "line_art_fracture_score",
    "cel_flatness_variance",
    "flat_region_edge_leakage",
)
FEATURE_SETS: dict[str, tuple[str, ...]] = {
    "metrics": LEGACY_FEATURES + ANIME_FEATURES,
    "legacy": LEGACY_FEATURES,
}
FEATURE_MODES = (*FEATURE_SETS, "embeddings")

RIDGE_LAMBDA = 1.0
MAX_PCA_DIMS = 8
# DINOv2 takes any multiple of 14. Scaling the long side keeps the whole
# panorama; a 224 centre crop would drop most of a tall one.
EMBED_LONG_SIDE = 448

_SOURCE_RE = re.compile(r"^(.*?)\s*-\s*\d+\s*\[")

Embedder = Callable[[Path], "np.ndarray | None"]
FitPredict = Callable[[np.ndarray, np.ndarray, np.ndarray], np.ndarray]


def resolve_path(path: str | Path) -> Path:
    """Absolute, else relative to the current directory, else to the repo root."""
    p = Path(path).expanduser()
    if p.is_absolute() or p.exists():
        return p
    return REPO_ROOT / p


def default_data_dir() -> Path:
    return Path(os.environ.get("ASP_BENCH_DATA_DIR", "~/Downloads/Data/Dump")).expanduser()


def load_rows(run: Path) -> list[dict[str, Any]]:
    """Bench rows from a result JSON or a ``run_history.py`` run directory."""
    if run.is_dir():
        rows = []
        for result in sorted(run.glob("*/result.json")):
            row = json.loads(result.read_text(encoding="utf-8"))
            row.setdefault("name", result.parent.name)
            row["_case_dir"] = str(result.parent)
            rows.append(row)
        return rows
    doc = json.loads(run.read_text(encoding="utf-8"))
    rows = doc if isinstance(doc, list) else doc.get("datasets", doc.get("results"))
    if not isinstance(rows, list):
        raise ValueError(f"{run}: no datasets or results list")
    return [row for row in rows if isinstance(row, dict) and row.get("name")]


def load_labels(path: Path) -> dict[str, float]:
    """Reviewed human ASP coherence scores by case name."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    return {
        str(name): float(entry["asp"])
        for name, entry in doc.items()
        if isinstance(entry, Mapping) and entry.get("reviewed") and entry.get("asp") is not None
    }


def source_group(row: Mapping[str, Any], data_dir: Path | None) -> str | None:
    """Series name from the dataset's frame files, or ``None``."""
    stems: list[str] = []
    case_dir = data_dir / str(row["name"]) if data_dir is not None else None
    if case_dir is not None and case_dir.is_dir():
        stems = sorted(p.name for p in case_dir.iterdir())
    stems.append(Path(str(row.get("anime_path") or "")).name)
    for stem in stems:
        match = _SOURCE_RE.match(stem)
        if match and match.group(1).strip():
            return match.group(1).strip()
    return None


def raw_asp_image(row: Mapping[str, Any], images_root: Path | None = None) -> Path | None:
    """The Raw ASP composite, else the published ASP image (fallbacks are already excluded)."""
    name = str(row["name"])
    case_dir = Path(row["_case_dir"]) if row.get("_case_dir") else None
    stage_dir = (row.get("paths") or {}).get("stage_dir")
    raw: list[Path | None] = [
        case_dir / "raw_asp.png" if case_dir else None,
        images_root / f"{name}_raw_asp.png" if images_root else None,
        resolve_path(row["raw_asp_path"]) if row.get("raw_asp_path") else None,
        resolve_path(stage_dir) / "raw_asp.png" if stage_dir else None,
    ]
    published: list[Path | None] = [
        case_dir / "asp.png" if case_dir else None,
        images_root / f"{name}_anime_stitch.png" if images_root else None,
        resolve_path(row["anime_path"]) if row.get("anime_path") else None,
    ]
    for path in raw + published:
        if path is not None and path.is_file():
            return path
    return None


def _case_image(
    row: Mapping[str, Any], images_root: Path | None, max_image_date: date | None, stats: Counter[str]
) -> Path | None:
    image = raw_asp_image(row, images_root)
    if image is None:
        stats["missing_image"] += 1
        return None
    if max_image_date is not None and date.fromtimestamp(image.stat().st_mtime) > max_image_date:
        stats["image_too_new"] += 1  # written by a later run than the row's metrics
        return None
    return image


@functools.cache
def _anime_metrics():
    # By file: the package __init__ pulls in torch, and the editable install
    # can resolve ``middleware`` to another checkout.
    spec = importlib.util.spec_from_file_location("_learned_proxy_anime_metrics", _ANIME_METRICS_PY)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {_ANIME_METRICS_PY}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def anime_features(path: Path) -> dict[str, float] | None:
    import cv2

    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if img is None:
        return None
    metrics = _anime_metrics()
    return {name: float(getattr(metrics, name)(img)) for name in ANIME_FEATURES}


def _metric_vector(
    row: Mapping[str, Any],
    names: Sequence[str],
    *,
    images_root: Path | None,
    max_image_date: date | None,
    recompute: bool,
    stats: Counter[str],
) -> list[float] | None:
    values = dict(row.get("metrics_asp") or {})
    missing = [f for f in names if values.get(f) is None]
    if missing and recompute and set(missing) <= set(ANIME_FEATURES):
        image = _case_image(row, images_root, max_image_date, stats)
        if image is None:
            return None
        got = anime_features(image)
        if got is not None:
            values.update({f: got[f] for f in missing})
            stats["recomputed"] += 1
    if any(values.get(f) is None for f in names):
        stats["missing_features"] += 1
        return None
    return [float(values[f]) for f in names]


def load_cases(
    rows: Sequence[Mapping[str, Any]],
    labels: Mapping[str, float],
    features: str = "metrics",
    *,
    data_dir: Path | None = None,
    images_root: Path | None = None,
    max_image_date: date | None = None,
    recompute: bool = True,
    embed: Embedder | None = None,
) -> tuple[list[dict[str, Any]], Counter[str]]:
    """Labeled true Raw ASP cases as ``{name, group, y, x}``, plus skip counts."""
    if features not in FEATURE_MODES:
        raise ValueError(f"unknown feature set {features!r}")
    if features == "embeddings" and embed is None:
        raise ValueError("embeddings mode needs an embedder")
    stats: Counter[str] = Counter()
    cases = []
    for row in rows:
        name = str(row["name"])
        if row.get("used_fallback"):
            stats["fallback"] += 1
            continue
        if name not in labels:
            stats["unlabeled"] += 1
            continue
        if features == "embeddings":
            image = _case_image(row, images_root, max_image_date, stats)
            vec = embed(image) if image is not None and embed is not None else None
            x = None if vec is None else [float(v) for v in np.ravel(vec)]
            if image is not None and x is None:
                stats["unreadable_image"] += 1
        else:
            x = _metric_vector(
                row,
                FEATURE_SETS[features],
                images_root=images_root,
                max_image_date=max_image_date,
                recompute=recompute,
                stats=stats,
            )
        if x is None:
            continue
        group = source_group(row, data_dir)
        if group is None:
            stats["ungrouped"] += 1
        cases.append({"name": name, "group": group or name, "y": labels[name], "x": x})
    return cases, stats


def _standardise(train: np.ndarray, test: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    mu = train.mean(axis=0)
    sd = train.std(axis=0)
    sd[sd == 0] = 1.0
    return (train - mu) / sd, (test - mu) / sd


def _ridge(train: np.ndarray, y: np.ndarray, test: np.ndarray, lam: float = RIDGE_LAMBDA) -> np.ndarray:
    a = np.hstack([np.ones((len(train), 1)), train])
    penalty = lam * np.eye(a.shape[1])
    penalty[0, 0] = 0.0  # bias is not shrunk
    coef = np.linalg.solve(a.T @ a + penalty, a.T @ y)
    return np.hstack([np.ones((len(test), 1)), test]) @ coef


def ridge_model(train: np.ndarray, y: np.ndarray, test: np.ndarray) -> np.ndarray:
    """Ridge on features standardised with training-fold statistics."""
    train_z, test_z = _standardise(train, test)
    return _ridge(train_z, y, test_z)


def pca_ridge_model(train: np.ndarray, y: np.ndarray, test: np.ndarray, max_dims: int = MAX_PCA_DIMS) -> np.ndarray:
    """Standardise, project on the training fold's top principal axes, then ridge."""
    train_z, test_z = _standardise(train, test)
    dims = max(1, min(max_dims, len(train) - 1, train.shape[1]))
    axes = np.linalg.svd(train_z, full_matrices=False)[2][:dims]
    return ridge_model(train_z @ axes.T, y, test_z @ axes.T)


def _pearson(a: np.ndarray, b: np.ndarray) -> float:
    if len(a) < 3 or np.std(a) == 0 or np.std(b) == 0:
        return float("nan")
    return float(np.corrcoef(a, b)[0, 1])


def _ranks(values: np.ndarray) -> np.ndarray:
    ranks = np.empty(len(values))
    ranks[np.argsort(values, kind="mergesort")] = np.arange(len(values))
    for value in np.unique(values):
        tied = values == value
        ranks[tied] = ranks[tied].mean()
    return ranks


def spearman(a: Sequence[float], b: Sequence[float]) -> float:
    a_arr, b_arr = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    return _pearson(_ranks(a_arr), _ranks(b_arr))


def leave_one_group_out(cases: Sequence[Mapping[str, Any]], model: FitPredict = ridge_model) -> dict[str, Any]:
    """Out-of-fold RMSE of ``model`` and of the training-fold mean, one source group held out per fold."""
    names = np.array([c["name"] for c in cases])
    groups = np.array([c["group"] for c in cases])
    x = np.array([c["x"] for c in cases], dtype=float)
    y = np.array([c["y"] for c in cases], dtype=float)
    pred = np.full(len(cases), np.nan)
    base = np.full(len(cases), np.nan)
    folds = []
    for group in sorted(set(groups.tolist())):
        test = groups == group
        train = ~test
        if not train.any():
            continue
        pred[test] = model(x[train], y[train], x[test])
        base[test] = y[train].mean()
        folds.append(
            {
                "group": group,
                "train": names[train].tolist(),
                "test": names[test].tolist(),
                "train_groups": sorted(set(groups[train].tolist())),
            }
        )
    done = ~np.isnan(pred)

    def rmse(p: np.ndarray) -> float:
        return float(np.sqrt(np.mean((p[done] - y[done]) ** 2))) if done.any() else float("nan")

    return {
        "n_groups": len(set(groups.tolist())),
        "n_cases": len(cases),
        "baseline_rmse": rmse(base),
        "model_rmse": rmse(pred),
        "spearman": spearman(pred[done], y[done]),
        "folds": folds,
    }


def dinov2_embedder() -> Embedder:
    """Frozen DINOv2 ViT-S/14 CLS embedding on CPU from the local torch hub cache.

    Raises ``RuntimeError`` when torch or the cached code/weights are missing;
    this diagnostic never downloads them.
    """
    try:
        import cv2
        import torch
    except ImportError as exc:
        raise RuntimeError(f"embeddings mode needs torch and cv2: {exc}") from exc
    hub = Path(torch.hub.get_dir())
    repo = hub / "facebookresearch_dinov2_main"
    weights = hub / "checkpoints" / "dinov2_vits14_pretrain.pth"
    if not (repo / "hubconf.py").is_file() or not weights.is_file():
        raise RuntimeError(f"DINOv2 ViT-S/14 is not cached (need {repo} and {weights})")
    model = torch.hub.load(str(repo), "dinov2_vits14", source="local", pretrained=False)
    model.load_state_dict(torch.load(weights, map_location="cpu"))
    model.eval()
    mean = torch.tensor([0.485, 0.456, 0.406]).view(3, 1, 1)
    std = torch.tensor([0.229, 0.224, 0.225]).view(3, 1, 1)

    def embed(path: Path) -> np.ndarray | None:
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is None:
            return None
        h, w = img.shape[:2]
        scale = EMBED_LONG_SIDE / max(h, w)
        size = [max(14, round(side * scale / 14) * 14) for side in (w, h)]
        rgb = cv2.cvtColor(cv2.resize(img, tuple(size), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)
        tensor = (torch.from_numpy(rgb).permute(2, 0, 1).float() / 255.0 - mean) / std
        with torch.inference_mode():
            return model(tensor[None])[0].double().numpy()

    return embed


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="M2.5b learned-proxy feasibility (non-gating, #1090).")
    ap.add_argument("--run", required=True, help="bench result JSON or run_history.py run directory")
    ap.add_argument("--labels", default=str(DEFAULT_LABELS), help="asp_evaluations_*.json (default: %(default)s)")
    ap.add_argument("--features", choices=FEATURE_MODES, default="metrics")
    ap.add_argument(
        "--data-dir",
        default=str(default_data_dir()),
        help="dataset folders whose frame names give the source series (default: $ASP_BENCH_DATA_DIR or %(default)s)",
    )
    ap.add_argument("--images-root", default=None, help="extra folder of <case>_raw_asp.png / <case>_anime_stitch.png")
    ap.add_argument(
        "--max-image-date",
        type=date.fromisoformat,
        default=None,
        help="skip images modified after YYYY-MM-DD (a later run overwrote them)",
    )
    ap.add_argument("--no-recompute", action="store_true", help="drop cases missing M2.5a metrics instead")
    return ap.parse_args(list(argv) if argv is not None else None)


def _print_feature_correlations(cases: Sequence[Mapping[str, Any]], names: Sequence[str]) -> None:
    ys = np.array([c["y"] for c in cases], dtype=float)
    print("Per-feature correlation with human ASP coherence (Pearson r, Spearman rho):")
    for i, name in enumerate(names):
        xs = np.array([c["x"][i] for c in cases], dtype=float)
        print(f"  {name:26s} r = {_pearson(xs, ys):+.3f}  rho = {spearman(xs, ys):+.3f}")


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    run_path = resolve_path(args.run)
    labels_path = resolve_path(args.labels)
    embed = None
    if args.features == "embeddings":
        try:
            embed = dinov2_embedder()
        except RuntimeError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    cases, stats = load_cases(
        load_rows(run_path),
        load_labels(labels_path),
        args.features,
        data_dir=resolve_path(args.data_dir),
        images_root=resolve_path(args.images_root) if args.images_root else None,
        max_image_date=args.max_image_date,
        recompute=not args.no_recompute,
        embed=embed,
    )
    print(f"run={run_path}")
    print(f"labels={labels_path}")
    reasons = ("fallback", "unlabeled", "missing_features", "missing_image", "image_too_new", "unreadable_image")
    excluded = {k: stats[k] for k in reasons if stats[k]}
    print(f"features={args.features}  excluded={excluded}  anime_metrics_recomputed={stats['recomputed']}")
    n_groups = len({c["group"] for c in cases})
    print(
        f"Loaded {len(cases)} true Raw ASP composites with reviewed labels in {n_groups} source groups "
        f"({stats['ungrouped']} without a parsable series name, each its own group)."
    )
    if n_groups < 2 or len(cases) < 3:
        print("Too few cases or groups to cross-validate.")
        return 1
    if args.features in FEATURE_SETS:
        print()
        _print_feature_correlations(cases, FEATURE_SETS[args.features])
    model = pca_ridge_model if args.features == "embeddings" else ridge_model
    result = leave_one_group_out(cases, model)
    print()
    print("Leave-one-source-group-out ridge vs constant training-fold mean:")
    print(f"  groups={result['n_groups']}  cases={result['n_cases']}")
    print(f"  baseline RMSE (train mean)  = {result['baseline_rmse']:.3f}")
    print(f"  ridge RMSE                  = {result['model_rmse']:.3f}")
    print(f"  ridge out-of-fold Spearman  = {result['spearman']:+.3f}")
    if result["model_rmse"] < result["baseline_rmse"]:
        gain = 100 * (1 - result["model_rmse"] / result["baseline_rmse"])
        print(f"  -> {gain:.1f}% RMSE reduction over the baseline")
    else:
        print("  -> no improvement over predicting the training-fold mean")
    print("Non-gating: human review stays the release criterion (roadmap §1).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
