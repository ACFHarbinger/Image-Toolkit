#!/usr/bin/env python3
"""
Phase 8 / Phase 9 — Hyperparameter sweep over fusion and decay settings.

Grid search over lambda_recency x fusion_method x rrf_k x (dense_weight,
sparse_weight); every value is a cre Settings field. Each combination is
scored as mean NDCG@K on the golden query set, best marked.

Usage:
    python middleware/scripts/cre_sweep.py [--k 10] [--csv out.csv]
        [--lambda 0.02,0.05,0.1] [--fusion rrf,dbsf] [--rrf-k 60]
        [--weights 1:1,1:0.5,0.5:1]

Requires a populated store at SQLITE_PATH:
    recommend ingest --input data/sample.json
"""

from __future__ import annotations

import csv
import itertools
import json
import math
import sys
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import click
from rich.console import Console
from rich.table import Table

console = Console()

GRID_FIELDS = ["lambda_recency", "fusion_method", "rrf_k", "dense_weight", "sparse_weight"]


def _csv(cast):
    return lambda ctx, param, value: [cast(v) for v in value.split(",") if v.strip()]


def _weights(ctx, param, value: str) -> list[tuple[float, float]]:
    pairs = []
    for pair in value.split(","):
        d, _, s = pair.partition(":")
        pairs.append((float(d), float(s)))
    return pairs


# ------------------------------------------------------------------
# Metric helpers (shared with evaluate.py)
# ------------------------------------------------------------------


def _relevance(item_id: str, expected_top: list[str], expected_absent: list[str]) -> int:
    if item_id in expected_absent:
        return -1
    if item_id in expected_top:
        return 2
    return 0


def ndcg_at_k(result_ids: list[str], golden: dict, k: int) -> float:
    top = golden["expected_top_ids"]
    absent = golden["expected_absent_ids"]
    rels = [max(0, _relevance(rid, top, absent)) for rid in result_ids[:k]]
    ideal = sorted(
        [max(0, _relevance(rid, top, absent)) for rid in top + result_ids[:k]],
        reverse=True,
    )[:k]

    def dcg(r: list[int]) -> float:
        return sum(v / math.log2(i + 2) for i, v in enumerate(r))

    idcg = dcg(ideal)
    return dcg(rels) / idcg if idcg > 0 else 0.0


def _evaluate_config(
    overrides: dict,
    golden_queries: list[dict],
    embedder,
    store,
    k: int,
) -> float:
    """Run all golden queries with *overrides* applied; return mean NDCG@K."""
    from middleware.src.cre.core.config import get_settings
    from middleware.src.cre.core.schema import FilterClause, ParsedQuery
    from middleware.src.cre.search.query_parser import _build_sql_filter
    from middleware.src.cre.search.retriever import HybridRetriever
    from middleware.src.cre.search.scorer import Scorer

    cfg = get_settings().model_copy(update=overrides)
    retriever = HybridRetriever(store, embedder, cfg)
    scorer = Scorer(cfg)

    ndcg_scores = []
    for gq in golden_queries:
        filter_clauses = [FilterClause(**f) for f in gq.get("parsed_filters", [])]
        parsed = ParsedQuery(
            semantic_query=gq.get("semantic_query", gq["query"]),
            filters=filter_clauses,
        )
        candidates = retriever.retrieve(
            parsed,
            top_k=min(k * cfg.rerank_fetch_multiplier, cfg.candidate_cap),
            sql_filter=_build_sql_filter(filter_clauses),
        )
        ranked = scorer.score(candidates, parsed)[:k]
        ndcg_scores.append(ndcg_at_k([r.item.id for r in ranked], gq, k))

    return sum(ndcg_scores) / len(ndcg_scores) if ndcg_scores else 0.0


# ------------------------------------------------------------------
# CLI
# ------------------------------------------------------------------


@click.command()
@click.option("--k", default=10, show_default=True)
@click.option(
    "--golden",
    "golden_path",
    default=str(Path(__file__).resolve().parents[1] / "test" / "cre" / "golden_queries.json"),
    show_default=True,
)
@click.option("--csv", "csv_path", default=None, help="Write results to this CSV.")
@click.option("--lambda", "lambdas", default="0.02,0.05,0.1", callback=_csv(float), help="LAMBDA_RECENCY values.")
@click.option("--fusion", "fusions", default="rrf,dbsf", callback=_csv(str.lower), help="FUSION_METHOD values.")
@click.option("--rrf-k", "rrf_ks", default="60", callback=_csv(int), help="RRF_K values (rrf only).")
@click.option(
    "--weights",
    default="1:1",
    callback=_weights,
    help="DENSE_WEIGHT:SPARSE_WEIGHT pairs, comma-separated.",
)
def sweep(
    k: int,
    golden_path: str,
    csv_path: Optional[str],
    lambdas: list[float],
    fusions: list[str],
    rrf_ks: list[int],
    weights: list[tuple[float, float]],
) -> None:
    """
    Grid search over the given Settings values.
    Prints NDCG@K for every combination and marks the best.
    """
    from middleware.src.cre.core.config import get_settings
    from middleware.src.cre.data.embedder import Embedder
    from middleware.src.cre.data.store import SQLiteStore

    golden_queries = json.loads(Path(golden_path).read_text())
    cfg = get_settings()
    embedder = Embedder(cfg.embed_model, cfg.embed_max_length, cfg.sparse_max_length)
    store = SQLiteStore(cfg)

    combinations = []
    for lam, fusion, (dw, sw) in itertools.product(lambdas, fusions, weights):
        for rk in rrf_ks if fusion == "rrf" else rrf_ks[:1]:
            combinations.append(dict(zip(GRID_FIELDS, (lam, fusion, rk, dw, sw), strict=True)))

    console.rule("[bold cyan]Hyperparameter Sweep[/bold cyan]")
    console.print(f"  {len(combinations)} combinations   Queries: {len(golden_queries)}   K={k}\n")

    results: list[dict] = []
    for combo in combinations:
        label = "  ".join(f"{f}={v}" for f, v in combo.items())
        with console.status(f"  Running {label}…"):
            score = _evaluate_config(combo, golden_queries, embedder, store, k)
        results.append({**combo, "mean_ndcg": round(score, 4)})
        console.print(f"  {label}  NDCG@{k} = {score:.4f}")

    best = max(results, key=lambda r: r["mean_ndcg"])

    table = Table(show_header=True, header_style="bold cyan", border_style="dim")
    for f in GRID_FIELDS:
        table.add_column(f, justify="center")
    table.add_column(f"NDCG@{k}", justify="right", width=10)
    table.add_column("", width=6)

    for r in sorted(results, key=lambda x: x["mean_ndcg"], reverse=True):
        is_best = r is best
        tag = "[bold green]★ best[/bold green]" if is_best else ""
        color = "green" if is_best else ("yellow" if r["mean_ndcg"] >= 0.4 else "red")
        table.add_row(
            *(str(r[f]) for f in GRID_FIELDS),
            f"[{color}]{r['mean_ndcg']:.4f}[/{color}]",
            tag,
        )

    console.print()
    console.print(table)
    console.print(
        "\n[bold green]Best config:[/bold green] "
        + "  ".join(f"{f.upper()}={best[f]}" for f in GRID_FIELDS)
        + f"  NDCG@{k}={best['mean_ndcg']:.4f}"
    )

    if csv_path:
        out = Path(csv_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=[*GRID_FIELDS, "mean_ndcg"])
            writer.writeheader()
            writer.writerows(results)
        console.print(f"[dim]Sweep results saved to {out}[/dim]")


if __name__ == "__main__":
    sweep()
