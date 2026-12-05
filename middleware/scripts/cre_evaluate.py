#!/usr/bin/env python3
"""
Offline evaluation against the golden query set; gates reranker and
retrieval changes.

Computes NDCG@K, Precision@5 and absent-id penalties for each query in
middleware/test/cre/golden_queries.json. Each golden query carries a
pre-parsed ``semantic_query`` and ``parsed_filters``, so no Claude call is
made. Retrieval, reranking and scoring mirror RecommendationPipeline.run
(no history boost, no explainer).

Usage:
    python middleware/scripts/cre_evaluate.py [--k 10] [--rerank] [--csv out.csv]
        [--data data/cre/sample.json --data data/cre/sample_books.json]
        [--fail-under 0.5] [--baseline baseline.json] [--write-baseline baseline.json]

Without --data it reads the store at SQLITE_PATH (run ``recommend ingest``
first); with --data it embeds those files into an in-memory store.

Exit codes: 0 pass, 1 mean NDCG@K below --fail-under or below the baseline
for this mode (rerank / no_rerank) by more than --tolerance, 2 bad input.

Baseline file: {"k": 10, "mean_ndcg": {"no_rerank": 0.71, "rerank": 0.78},
"embed_model": "...", "data": [...]}. Record it with --write-baseline from a
run against the real models; a mode missing from it is not gated.
"""

from __future__ import annotations

import csv
import io
import json
import math
import sys
from pathlib import Path
from typing import Any, Optional

# Make the repo root importable from middleware/scripts/
_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO))

import click  # noqa: E402
from rich.console import Console  # noqa: E402
from rich.markup import escape  # noqa: E402
from rich.table import Table  # noqa: E402

console = Console()

DEFAULT_GOLDEN = _REPO / "middleware" / "test" / "cre" / "golden_queries.json"
SAMPLE_DATA = (_REPO / "data" / "cre" / "sample.json", _REPO / "data" / "cre" / "sample_books.json")


# ------------------------------------------------------------------
# Metric helpers
# ------------------------------------------------------------------


def _relevance(item_id: str, expected_top: list[str], expected_absent: list[str]) -> int:
    if item_id in expected_absent:
        return -1  # penalised — should not appear
    if item_id in expected_top:
        return 2  # highly relevant
    return 0  # not judged


def ndcg_at_k(result_ids: list[str], golden: dict, k: int) -> float:
    top = golden["expected_top_ids"]
    absent = golden["expected_absent_ids"]
    rels = [max(0, _relevance(rid, top, absent)) for rid in result_ids[:k]]
    ideal = [2] * min(len(top), k)

    def dcg(r: list[int]) -> float:
        return sum(v / math.log2(i + 2) for i, v in enumerate(r))

    idcg = dcg(ideal)
    return dcg(rels) / idcg if idcg > 0 else 0.0


def precision_at_k(result_ids: list[str], golden: dict, k: int) -> float:
    top = golden["expected_top_ids"]
    hits = sum(1 for rid in result_ids[:k] if rid in top)
    return hits / k if k else 0.0


def penalty_score(result_ids: list[str], golden: dict, k: int) -> int:
    absent = golden["expected_absent_ids"]
    return sum(1 for rid in result_ids[:k] if rid in absent)


# ------------------------------------------------------------------
# Store and embedder helpers
# ------------------------------------------------------------------


class MemoEmbedder:
    """Wraps an embedder so repeated query texts are encoded once (sweeps)."""

    def __init__(self, inner: Any):
        self._inner = inner
        self._dense: dict[str, list[float]] = {}
        self._sparse: dict[str, tuple[list[int], list[float]]] = {}

    def embed_dense(self, text: str) -> list[float]:
        if text not in self._dense:
            self._dense[text] = self._inner.embed_dense(text)
        return self._dense[text]

    def embed_sparse(self, text: str) -> tuple[list[int], list[float]]:
        if text not in self._sparse:
            self._sparse[text] = self._inner.embed_sparse(text)
        return self._sparse[text]

    def embed_batch(self, *args: Any, **kwargs: Any) -> Any:
        return self._inner.embed_batch(*args, **kwargs)


def load_items(data_paths: list[Path]) -> list:
    """Validate *data_paths*; raise ValueError/OSError on unreadable or invalid input."""
    from middleware.src.cre.data.ingest import load_and_validate

    items = []
    for path in data_paths:
        valid, skipped = load_and_validate(Path(path), Console(file=io.StringIO()))
        if skipped:
            raise ValueError(f"{path}: {len(skipped)} invalid item(s); run `recommend ingest` on it to see them")
        items.extend(valid)
    return items


def build_store(data_paths: list[Path], embedder: Any, cfg: Any, items: Optional[list] = None) -> Any:
    """Embed *data_paths* (or pre-loaded *items*) into a fresh in-memory SQLiteStore."""
    from middleware.src.cre.data.store import SQLiteStore

    if items is None:
        items = load_items(data_paths)
    store = SQLiteStore(cfg.model_copy(update={"sqlite_path": ":memory:"}))
    store.create_collection()
    store.upsert(embedder.embed_batch(items, batch_size=cfg.batch_size))
    return store


def open_store(data_paths: list[Path], embedder: Any, cfg: Any) -> Any:
    """Return the store to evaluate; bad input exits 2 so it never reads as a regression."""
    import sqlite3

    from middleware.src.cre.data.store import SQLiteStore

    # Only loading is guarded: an embedding failure is a crash, not bad input.
    try:
        items = load_items(data_paths) if data_paths else None
        if items is None:
            if cfg.sqlite_path != ":memory:" and not Path(cfg.sqlite_path).is_file():
                raise ValueError(f"no store at {cfg.sqlite_path}; run `recommend ingest` or pass --data")
            store = SQLiteStore(cfg)
            if store.collection_info()["points_count"] == 0:
                raise ValueError(f"store at {cfg.sqlite_path} is empty; run `recommend ingest` or pass --data")
            return store
    except (OSError, ValueError, sqlite3.Error) as e:
        console.print(f"[red]Error:[/red] {escape(str(e))}")
        sys.exit(2)
    return build_store(data_paths, embedder, cfg, items=items)


# ------------------------------------------------------------------
# Query runner (uses pre-parsed filters — no Claude dependency)
# ------------------------------------------------------------------


def run_golden_query(gq: dict, retriever: Any, scorer: Any, reranker: Any, top_k: int, cfg: Any) -> list[str]:
    """Run one golden query the way RecommendationPipeline.run does; return ids."""
    from middleware.src.cre.core.schema import FilterClause, ParsedQuery
    from middleware.src.cre.search.query_parser import _build_sql_filter

    raw_filters = gq.get("parsed_filters", [])
    clauses = [FilterClause(**f) for f in raw_filters]
    parsed = ParsedQuery(semantic_query=gq.get("semantic_query", gq["query"]), filters=clauses, raw_filters=raw_filters)

    mult = cfg.rerank_fetch_multiplier if reranker else cfg.fetch_multiplier
    pool = top_k * cfg.pool_multiplier
    candidates = retriever.retrieve(
        parsed, top_k=min(top_k * mult, cfg.candidate_cap), sql_filter=_build_sql_filter(clauses)
    )
    if reranker and candidates:
        candidates = reranker.rerank(query=parsed.semantic_query or gq["query"], candidates=candidates, top_n=pool)
    ranked = scorer.score(candidates[:pool], parsed)[:top_k]
    return [r.item.id for r in ranked]


def evaluate_queries(
    golden: list[dict], store: Any, embedder: Any, cfg: Any, k: int, reranker: Any = None
) -> list[dict]:
    """Per-query metrics rows for *golden* against *store*."""
    from middleware.src.cre.search.retriever import HybridRetriever
    from middleware.src.cre.search.scorer import Scorer

    retriever = HybridRetriever(store, embedder, cfg)
    scorer = Scorer(cfg)
    rows = []
    for gq in golden:
        ids = run_golden_query(gq, retriever, scorer, reranker, k, cfg)
        rows.append(
            {
                "query": gq["query"],
                "ndcg": round(ndcg_at_k(ids, gq, k), 4),
                "precision_at_5": round(precision_at_k(ids, gq, min(5, k)), 4),
                "penalties": penalty_score(ids, gq, k),
                "result_ids": "|".join(ids),
            }
        )
    return rows


def mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def mode_name(rerank: bool) -> str:
    return "rerank" if rerank else "no_rerank"


def check_gates(
    mean_ndcg: float,
    k: int,
    mode: str,
    fail_under: Optional[float] = None,
    baseline: Optional[dict] = None,
    tolerance: float = 0.0,
) -> list[str]:
    """Reasons the run fails its gates; empty when it passes."""
    failures = []
    if fail_under is not None and mean_ndcg < fail_under:
        failures.append(f"mean NDCG@{k} {mean_ndcg:.4f} < --fail-under {fail_under:.4f}")
    if baseline is not None:
        if baseline.get("k", k) != k:
            failures.append(f"baseline was recorded at k={baseline['k']}, this run uses k={k}")
        else:
            ref = baseline.get("mean_ndcg", {}).get(mode)
            if ref is not None and mean_ndcg < ref - tolerance:
                failures.append(
                    f"mean NDCG@{k} {mean_ndcg:.4f} regressed from baseline {ref:.4f} ({mode}, tolerance {tolerance})"
                )
    return failures


def write_baseline(path: Path, k: int, mode: str, mean_ndcg: float, embed_model: str, data: list[str]) -> None:
    """Record *mean_ndcg* for *mode*, keeping the other mode's entry."""
    current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if current.get("k", k) != k:
        current = {}
    current.update({"k": k, "embed_model": embed_model, "data": data})
    current.setdefault("mean_ndcg", {})[mode] = round(mean_ndcg, 4)
    path.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")


def _print_table(rows: list[dict], k: int, mean_ndcg: float, mean_prec: float) -> None:
    table = Table(show_header=True, header_style="bold cyan", border_style="dim")
    table.add_column("Query", max_width=42)
    table.add_column(f"NDCG@{k}", width=9, justify="right")
    table.add_column("P@5", width=7, justify="right")
    table.add_column("Pen", width=5, justify="right")
    for row in rows:
        color = "green" if row["ndcg"] >= 0.7 else ("yellow" if row["ndcg"] >= 0.4 else "red")
        table.add_row(
            row["query"][:40],
            f"[{color}]{row['ndcg']:.4f}[/{color}]",
            f"{row['precision_at_5']:.4f}",
            str(row["penalties"]) if row["penalties"] else "[dim]0[/dim]",
        )
    table.add_section()
    table.add_row("[bold]MEAN[/bold]", f"[bold]{mean_ndcg:.4f}[/bold]", f"[bold]{mean_prec:.4f}[/bold]", "")
    console.print()
    console.print(table)


# ------------------------------------------------------------------
# CLI
# ------------------------------------------------------------------


@click.command()
@click.option("--k", default=10, show_default=True, type=click.IntRange(min=1), help="Cut-off for NDCG.")
@click.option("--rerank", is_flag=True, default=False, help="Enable the cross-encoder reranker.")
@click.option(
    "--golden",
    "golden_path",
    default=str(DEFAULT_GOLDEN),
    show_default=True,
    type=click.Path(exists=True, dir_okay=False),
    help="Golden queries JSON.",
)
@click.option(
    "--data",
    "data_paths",
    multiple=True,
    type=click.Path(exists=True, dir_okay=False),
    help="Embed this ingest-format file into an in-memory store (repeatable). Default: the SQLITE_PATH store.",
)
@click.option("--csv", "csv_path", default=None, help="Write per-query metrics to this CSV file.")
@click.option("--fail-under", type=float, default=None, help="Exit 1 when mean NDCG@K is below this.")
@click.option(
    "--baseline",
    "baseline_path",
    default=None,
    type=click.Path(exists=True, dir_okay=False),
    help="Exit 1 when mean NDCG@K drops below this file's value for the mode.",
)
@click.option("--tolerance", default=0.005, show_default=True, help="Allowed drop below the baseline.")
@click.option("--write-baseline", "write_baseline_path", default=None, help="Record this run's mean NDCG@K here.")
def evaluate(
    k: int,
    rerank: bool,
    golden_path: str,
    data_paths: tuple[str, ...],
    csv_path: Optional[str],
    fail_under: Optional[float],
    baseline_path: Optional[str],
    tolerance: float,
    write_baseline_path: Optional[str],
) -> None:
    """Evaluate retrieval (and optionally the reranker) against the golden query set."""
    from middleware.src.cre.core.config import get_settings
    from middleware.src.cre.data.embedder import Embedder

    try:
        golden = json.loads(Path(golden_path).read_text(encoding="utf-8"))
        baseline = json.loads(Path(baseline_path).read_text(encoding="utf-8")) if baseline_path else None
    except (OSError, ValueError) as e:
        console.print(f"[red]Error:[/red] {escape(str(e))}")
        sys.exit(2)

    cfg = get_settings()
    embedder = Embedder(cfg.embed_model, cfg.embed_max_length, cfg.sparse_max_length)
    store = open_store([Path(p) for p in data_paths], embedder, cfg)
    reranker = None
    if rerank:
        from middleware.src.cre.search.reranker import Reranker

        reranker = Reranker(cfg)

    mode = mode_name(rerank)
    console.rule("[bold cyan]Evaluation[/bold cyan]")
    console.print(f"  Golden queries : {len(golden)}   Mode: {mode}   Store: {list(data_paths) or cfg.sqlite_path}")

    rows = evaluate_queries(golden, store, embedder, cfg, k, reranker)
    mean_ndcg = mean([r["ndcg"] for r in rows])
    mean_prec = mean([r["precision_at_5"] for r in rows])
    _print_table(rows, k, mean_ndcg, mean_prec)
    console.print(f"\n[bold]Mean NDCG@{k}:[/bold] {mean_ndcg:.4f}   [bold]Mean P@5:[/bold] {mean_prec:.4f}")

    if csv_path and rows:
        out = Path(csv_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        console.print(f"[dim]Results saved to {out}[/dim]")

    if write_baseline_path:
        write_baseline(Path(write_baseline_path), k, mode, mean_ndcg, cfg.embed_model, list(data_paths))
        console.print(f"[dim]Baseline ({mode}) written to {write_baseline_path}[/dim]")

    failures = check_gates(mean_ndcg, k, mode, fail_under, baseline, tolerance)
    for msg in failures:
        console.print(f"[red]FAIL:[/red] {msg}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    evaluate()
