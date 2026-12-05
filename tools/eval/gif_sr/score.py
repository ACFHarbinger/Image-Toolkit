"""Score a corpus manifest and write JSON plus an HTML contact sheet."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import numpy as np
from PIL import Image

from tools.eval.gif_sr.corpus import ensure_outside_repo, gif_properties, load_manifest
from tools.eval.gif_sr.metrics import bounded_reading, psnr, ssim, temporal_warping_error
from tools.eval.gif_sr.niqe import harness_pristine_model, niqe
from tools.eval.gif_sr.perceptual import dists_reading, lpips_reading, musiq_reading
from tools.eval.gif_sr.report import render_html
from tools.eval.gif_sr.types import MetricReading


def score_corpus(corpus: Path, report_html: Path, weights_dir: Path | None = None) -> dict[str, object]:
    """Score ``corpus`` and write ``report_html`` plus a sibling ``.json`` file."""
    html_path = ensure_outside_repo(report_html)
    manifest = load_manifest(corpus)
    model_id = harness_pristine_model().model_id
    cases = []
    for row in _rows(manifest, "cases"):
        cases.append(_score_case(corpus, row, weights_dir, model_id))
    gifs = [_check_gif(corpus, row) for row in _rows(manifest, "gifs")]
    report: dict[str, object] = {
        "corpus": str(corpus),
        "niqe_model": model_id,
        "cases": cases,
        "gifs": gifs,
    }
    html_path.parent.mkdir(parents=True, exist_ok=True)
    render_html(report, html_path)
    json_path = html_path.with_suffix(".json")
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def _score_case(corpus: Path, row: dict[str, object], weights_dir: Path | None, model_id: str) -> dict[str, object]:
    reference_path = corpus / str(row["reference"])
    restored_path = corpus / str(row["restored"])
    reference = _load_png(reference_path)
    restored = _load_png(restored_path)
    clip = [_load_png(corpus / str(name)) for name in _strings(row.get("clip"))]
    readings = [
        _safe("psnr", lambda: psnr(reference, restored)),
        _safe("ssim", lambda: ssim(reference, restored)),
        _safe("niqe", lambda: niqe(restored)),
        _safe("niqe_reference", lambda: niqe(reference)),
        _safe("temporal_warping_error", lambda: temporal_warping_error(clip)),
        lpips_reading(reference, restored, weights_dir),
        dists_reading(reference, restored, weights_dir),
        musiq_reading(restored, weights_dir),
    ]
    return {
        "id": row.get("id"),
        "niqe_model": model_id,
        "reference_png": str(reference_path),
        "restored_png": str(restored_path),
        "metrics": [item.to_json() for item in readings],
    }


def _check_gif(corpus: Path, row: dict[str, object]) -> dict[str, object]:
    path = corpus / str(row["path"])
    try:
        actual = gif_properties(path)
    except (OSError, ValueError) as exc:
        return {"id": row.get("id"), "ok": False, "detail": str(exc)}
    mismatches: list[str] = []
    for key in ("frames", "size", "loop", "durations_ms", "transparency"):
        if actual.get(key) != row.get(key):
            mismatches.append(f"{key}: expected {row.get(key)!r}, got {actual.get(key)!r}")
    disposals = actual.get("disposal")
    expected_disposal = row.get("disposal")
    if (
        expected_disposal is not None
        and isinstance(disposals, list)
        and any(item != expected_disposal for item in disposals)
    ):
        mismatches.append(f"disposal: expected {expected_disposal}, got {disposals}")
    detail = "matches manifest" if not mismatches else "; ".join(mismatches)
    return {"id": row.get("id"), "ok": not mismatches, "detail": detail}


def _safe(name: str, function: Callable[[], float]) -> MetricReading:
    try:
        value = function()
    except (ValueError, OSError) as exc:
        return MetricReading(name, None, False, str(exc))
    return bounded_reading(name, value)


def _load_png(path: Path) -> np.ndarray:
    with Image.open(path) as image:
        return np.asarray(image.convert("RGB"))


def _rows(manifest: dict[str, object], key: str) -> list[dict[str, object]]:
    rows = manifest.get(key, [])
    if not isinstance(rows, list):
        raise ValueError(f"manifest {key} must be a list")
    return [row for row in rows if isinstance(row, dict)]


def _strings(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]
