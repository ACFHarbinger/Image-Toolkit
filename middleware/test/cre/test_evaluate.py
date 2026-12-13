"""Offline eval harness: metrics, gates, and an end-to-end smoke run of
cre_evaluate.py and cre_sweep.py with the mock embedder (no weights).

MockEmbedder vectors come from hash(), which is salted per process, so the
smoke runs assert ranges and gate behaviour, never NDCG values.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from middleware.test.cre.conftest import MockEmbedder

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ev = _load("cre_evaluate")
sweep_mod = _load("cre_sweep")

_GQ = {"expected_top_ids": ["a", "b"], "expected_absent_ids": ["x"]}


# ------------------------------------------------------------------
# metrics
# ------------------------------------------------------------------


def test_perfect_ranking_scores_one():
    assert ev.ndcg_at_k(["a", "b", "c"], _GQ, 10) == pytest.approx(1.0)


def test_ndcg_orders_and_bounds():
    worse = ev.ndcg_at_k(["c", "a", "b"], _GQ, 10)
    assert 0.0 < worse < 1.0
    assert ev.ndcg_at_k(["c", "d"], _GQ, 10) == 0.0
    assert ev.ndcg_at_k(["a"], _GQ, 1) == pytest.approx(1.0)  # ideal is cut at k too
    assert ev.ndcg_at_k(["a"], {"expected_top_ids": [], "expected_absent_ids": []}, 10) == 0.0


def test_precision_and_penalty():
    assert ev.precision_at_k(["a", "x", "c", "b", "d"], _GQ, 5) == pytest.approx(0.4)
    assert ev.penalty_score(["a", "x", "c"], _GQ, 10) == 1
    assert ev.penalty_score(["a", "c", "x"], _GQ, 2) == 0


def test_check_gates():
    assert ev.check_gates(0.5, 10, "no_rerank") == []
    assert ev.check_gates(0.5, 10, "no_rerank", fail_under=0.6)
    base = {"k": 10, "mean_ndcg": {"no_rerank": 0.7}}
    assert ev.check_gates(0.699, 10, "no_rerank", baseline=base, tolerance=0.005) == []
    assert ev.check_gates(0.69, 10, "no_rerank", baseline=base, tolerance=0.005)
    assert ev.check_gates(0.1, 10, "rerank", baseline=base) == []  # mode not recorded
    assert ev.check_gates(0.9, 5, "no_rerank", baseline=base)  # k mismatch


def test_write_baseline_keeps_other_mode(tmp_path):
    path = tmp_path / "b.json"
    ev.write_baseline(path, 10, "no_rerank", 0.61234, "m", ["d.json"])
    ev.write_baseline(path, 10, "rerank", 0.7, "m", ["d.json"])
    assert json.loads(path.read_text())["mean_ndcg"] == {"no_rerank": 0.6123, "rerank": 0.7}


def test_memo_embedder_encodes_each_query_once():
    calls = []

    class _Counting(MockEmbedder):
        def embed_dense(self, text):
            calls.append(text)
            return super().embed_dense(text)

    memo = ev.MemoEmbedder(_Counting())
    memo.embed_dense("q")
    memo.embed_dense("q")
    assert calls == ["q"]


# ------------------------------------------------------------------
# end-to-end smoke runs
# ------------------------------------------------------------------


@pytest.fixture
def mocked(monkeypatch, tmp_path):
    from middleware.src.cre.core import config
    from middleware.src.cre.data import embedder as embedder_mod

    cfg = config.Settings(anthropic_api_key=None, sqlite_path=str(tmp_path / "unused.db"))
    monkeypatch.setattr(config, "_settings", cfg)
    monkeypatch.setattr(embedder_mod, "Embedder", lambda *a, **k: MockEmbedder())
    return tmp_path


def _data_args() -> list[str]:
    return [a for p in ev.SAMPLE_DATA for a in ("--data", str(p))]


def test_golden_ids_exist_in_sample_data():
    ids = {i["id"] for p in ev.SAMPLE_DATA for i in json.loads(p.read_text(encoding="utf-8"))}
    golden = json.loads(ev.DEFAULT_GOLDEN.read_text(encoding="utf-8"))
    for gq in golden:
        assert set(gq["expected_top_ids"] + gq["expected_absent_ids"]) <= ids, gq["query"]


def test_evaluate_queries_on_sample_data(mocked):
    from middleware.src.cre.core.config import get_settings

    cfg = get_settings()
    emb = MockEmbedder()
    store = ev.build_store(list(ev.SAMPLE_DATA), emb, cfg)
    golden = json.loads(ev.DEFAULT_GOLDEN.read_text(encoding="utf-8"))
    rows = ev.evaluate_queries(golden, store, emb, cfg, 10)
    assert len(rows) == len(golden)
    assert all(0.0 <= r["ndcg"] <= 1.0 and 0.0 <= r["precision_at_5"] <= 1.0 for r in rows)


def test_golden_filters_admit_their_expected_ids(mocked):
    """A filter that excludes an expected id caps that query below 1.0 for any ranker."""
    from middleware.src.cre.core.config import get_settings
    from middleware.src.cre.core.schema import FilterClause
    from middleware.src.cre.search.query_parser import _build_sql_filter

    store = ev.build_store(list(ev.SAMPLE_DATA), MockEmbedder(), get_settings())
    for gq in json.loads(ev.DEFAULT_GOLDEN.read_text(encoding="utf-8")):
        where, params = _build_sql_filter([FilterClause(**f) for f in gq["parsed_filters"]])
        admitted = {r["id"] for r in store.fetch_filtered(where, params, limit=-1)}
        assert set(gq["expected_top_ids"]) <= admitted, gq["query"]


def test_reranker_path_uses_rerank_sizing(mocked):
    from middleware.src.cre.core.config import get_settings

    cfg = get_settings()
    seen = []

    class _Rerank:
        def rerank(self, query, candidates, top_n):
            seen.append((len(candidates), top_n))
            return list(reversed(candidates))[:top_n]

    emb = MockEmbedder()
    store = ev.build_store(list(ev.SAMPLE_DATA), emb, cfg)
    golden = json.loads(ev.DEFAULT_GOLDEN.read_text(encoding="utf-8"))[:1]
    ev.evaluate_queries(golden, store, emb, cfg, 2, reranker=_Rerank())
    assert seen and seen[0][1] == 2 * cfg.pool_multiplier


def test_evaluate_cli_gates(mocked):
    runner = CliRunner()
    ok = runner.invoke(ev.evaluate, [*_data_args(), "--fail-under", "0"], catch_exceptions=False)
    assert ok.exit_code == 0, ok.output
    assert "Mean NDCG@10" in ok.output

    bad = runner.invoke(ev.evaluate, [*_data_args(), "--fail-under", "1.01"], catch_exceptions=False)
    assert bad.exit_code == 1
    assert "FAIL" in bad.output

    base = mocked / "baseline.json"
    base.write_text(json.dumps({"k": 10, "mean_ndcg": {"no_rerank": 1.01}}), encoding="utf-8")
    reg = runner.invoke(ev.evaluate, [*_data_args(), "--baseline", str(base)], catch_exceptions=False)
    assert reg.exit_code == 1 and "regressed" in reg.output


def test_evaluate_cli_writes_baseline_then_passes_it(mocked):
    runner = CliRunner()
    base = mocked / "baseline.json"
    first = runner.invoke(ev.evaluate, [*_data_args(), "--write-baseline", str(base)], catch_exceptions=False)
    assert first.exit_code == 0
    recorded = json.loads(base.read_text(encoding="utf-8"))
    assert recorded["k"] == 10 and 0.0 <= recorded["mean_ndcg"]["no_rerank"] <= 1.0
    again = runner.invoke(ev.evaluate, [*_data_args(), "--baseline", str(base)], catch_exceptions=False)
    assert again.exit_code == 0, again.output


def test_evaluate_cli_reads_sqlite_path_store(mocked):
    from middleware.src.cre.core.config import get_settings
    from middleware.src.cre.data.ingest import load_and_validate
    from middleware.src.cre.data.store import SQLiteStore

    store = SQLiteStore(get_settings())
    store.create_collection()
    for p in ev.SAMPLE_DATA:
        store.upsert(MockEmbedder().embed_batch(load_and_validate(p)[0]))
    store.close()
    res = CliRunner().invoke(ev.evaluate, ["--fail-under", "0"], catch_exceptions=False)
    assert res.exit_code == 0, res.output


def test_sweep_cli_smoke(mocked):
    csv_path = mocked / "sweep.csv"
    res = CliRunner().invoke(
        sweep_mod.sweep,
        [*_data_args(), "--lambda", "0.05", "--fusion", "rrf,dbsf", "--csv", str(csv_path)],
        catch_exceptions=False,
    )
    assert res.exit_code == 0, res.output
    assert "Best config" in res.output
    assert len(csv_path.read_text(encoding="utf-8").splitlines()) == 3


_BAD_RECORD = {"id": "x", "title": "X", "type": "anime", "rating": 42}


@pytest.mark.parametrize("cmd", ["evaluate", "sweep"])
@pytest.mark.parametrize(
    "content",
    [json.dumps({"a": 1}), json.dumps([_BAD_RECORD]), "[{not json"],
    ids=["not-array", "invalid-record", "malformed"],
)
def test_bad_data_exits_2_not_regression(mocked, cmd, content):
    bad = mocked / "bad.json"
    bad.write_text(content, encoding="utf-8")
    fn = ev.evaluate if cmd == "evaluate" else sweep_mod.sweep
    res = CliRunner().invoke(fn, ["--data", str(bad)])
    assert res.exit_code == 2, res.output
    assert "Traceback" not in res.output and "Error:" in res.output


@pytest.mark.parametrize("cmd", ["evaluate", "sweep"])
def test_missing_or_empty_sqlite_store_exits_2(mocked, cmd):
    from middleware.src.cre.core.config import get_settings
    from middleware.src.cre.data.store import SQLiteStore

    fn = ev.evaluate if cmd == "evaluate" else sweep_mod.sweep
    missing = CliRunner().invoke(fn, [])
    assert missing.exit_code == 2 and "no store" in missing.output
    assert not Path(get_settings().sqlite_path).exists()

    store = SQLiteStore(get_settings())
    store.create_collection()
    store.close()
    empty = CliRunner().invoke(fn, [])
    assert empty.exit_code == 2 and "empty" in empty.output


def test_sweep_bad_golden_exits_2(mocked):
    bad = mocked / "golden.json"
    bad.write_text("{oops", encoding="utf-8")
    res = CliRunner().invoke(sweep_mod.sweep, ["--golden", str(bad), *_data_args()])
    assert res.exit_code == 2 and "Traceback" not in res.output
