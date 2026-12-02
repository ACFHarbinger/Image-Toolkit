"""Every CRE tunable is read from Settings rather than a literal."""

from __future__ import annotations

import sys

from middleware.src.cre.core.config import Settings
from middleware.src.cre.core.schema import MediaItem, ScoredCandidate


def _cands(n: int) -> list[ScoredCandidate]:
    return [ScoredCandidate(item=MediaItem(id=str(i), title=f"T{i}"), rrf_score=1.0 / (i + 1)) for i in range(n)]


class _SpyRetriever:
    def __init__(self, n: int) -> None:
        self.n = n
        self.top_k: int | None = None

    def retrieve(self, parsed, top_k=None, sql_filter=None):
        self.top_k = top_k
        return _cands(min(self.n, top_k or self.n))


class _SpyScorer:
    def __init__(self, cfg: Settings) -> None:
        from middleware.src.cre.search.scorer import Scorer

        self._inner = Scorer(cfg)
        self.seen = 0

    def score(self, candidates, parsed=None, history=None):
        self.seen = len(candidates)
        return self._inner.score(candidates, parsed, history)


class _SpyReranker:
    def __init__(self) -> None:
        self.top_n: int | None = None

    def rerank(self, query, candidates, top_n=None):
        self.top_n = top_n
        return candidates[:top_n]


class _SpyStore:
    def __init__(self) -> None:
        self.limit: int | None = None

    def fetch_filtered(self, where_clause="", params=None, limit=500):
        self.limit = limit
        return []


def _pipeline(cfg: Settings, top_k: int, rerank: bool = False):
    from middleware.src.cre.search.pipeline import RecommendationPipeline
    from middleware.src.cre.search.query_parser import QueryParser

    p = RecommendationPipeline.__new__(RecommendationPipeline)
    p._cfg = cfg
    p._top_k = top_k
    p._use_reranker = rerank
    p._explain = False
    p._use_history = True
    p._parser = QueryParser(cfg)
    p._retriever = _SpyRetriever(1000)
    p._scorer = _SpyScorer(cfg)
    p._explainer = None
    p._reranker = _SpyReranker() if rerank else None
    p._store = _SpyStore()
    return p


def test_fetch_multiplier_and_cap():
    cfg = Settings(sqlite_path=":memory:", fetch_multiplier=3, candidate_cap=1000)
    p = _pipeline(cfg, top_k=4)
    p.run("q")
    assert p._retriever.top_k == 12

    cfg = Settings(sqlite_path=":memory:", candidate_cap=5)
    p = _pipeline(cfg, top_k=4)
    p.run("q")
    assert p._retriever.top_k == 5


def test_rerank_multiplier_and_pool():
    cfg = Settings(sqlite_path=":memory:", rerank_fetch_multiplier=5, pool_multiplier=3)
    p = _pipeline(cfg, top_k=4, rerank=True)
    results = p.run("q")
    assert p._retriever.top_k == 20
    assert p._reranker.top_n == 12
    assert p._scorer.seen == 12
    assert len(results) == 4


def test_pool_multiplier_bounds_scoring_without_rerank():
    cfg = Settings(sqlite_path=":memory:", fetch_multiplier=10, pool_multiplier=1)
    p = _pipeline(cfg, top_k=3)
    p.run("q")
    assert p._retriever.top_k == 30
    assert p._scorer.seen == 3


def test_history_limit():
    p = _pipeline(Settings(sqlite_path=":memory:", history_limit=7), top_k=2)
    p.run("q")
    assert p._store.limit == 7


def test_query_cache_size():
    from middleware.src.cre.search.query_parser import QueryParser

    parser = QueryParser(Settings(sqlite_path=":memory:", query_cache_size=2))
    for q in ("a", "b", "c"):
        parser.parse(q)
    assert len(parser._cache) == 2


def test_embed_lengths_reach_embedder():
    from middleware.src.cre.search.retriever import HybridRetriever

    cfg = Settings(sqlite_path=":memory:", embed_max_length=128, sparse_max_length=64)
    emb = HybridRetriever(store=_SpyStore(), settings=cfg)._embedder  # lazy: no model load
    assert (emb._max_length, emb._sparse_max_length) == (128, 64)


def test_llm_max_tokens(monkeypatch):
    import types

    seen: dict = {}

    class _Msgs:
        def create(self, **kw):
            seen.update(kw)
            raise RuntimeError("stop")

    class _Client:
        def __init__(self, **kw):
            self.messages = _Msgs()

    fake = types.ModuleType("anthropic")
    fake.Anthropic = _Client  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "anthropic", fake)

    from middleware.src.cre.search.query_parser import QueryParser

    cfg = Settings(sqlite_path=":memory:", anthropic_api_key="sk-x", llm_max_tokens=99)
    QueryParser(cfg).parse("anything")
    assert seen["max_tokens"] == 99


def test_reranker_max_chars_and_default_keeps_all(monkeypatch):
    from middleware.src.cre.search import reranker as rr

    seen: list = []

    class _Model:
        def compute_score(self, pairs, normalize=True):
            seen.extend(pairs)
            return [0.5] * len(pairs)

    monkeypatch.setattr(rr, "_get_reranker", lambda name: _Model())
    cands = [ScoredCandidate(item=MediaItem(id=str(i), title="T", review="x" * 50), rrf_score=0.1) for i in range(5)]
    out = rr.Reranker(Settings(sqlite_path=":memory:", rerank_max_chars=10)).rerank("q", cands)
    assert len(out) == 5
    assert all(len(text) == 10 for _, text in seen)
