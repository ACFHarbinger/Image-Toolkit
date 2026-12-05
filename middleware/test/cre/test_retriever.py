"""
Tests for src/retriever.py — HybridRetriever and payload-to-item conversion.

Uses real in-memory SQLite via the cfg fixture.
"""

from __future__ import annotations

from middleware.src.cre.core.schema import MediaItem, ParsedQuery, ScoredCandidate


class TestPayloadToItem:
    """Unit-tests for the _payload_to_item helper (no SQLite needed)."""

    def test_basic_mapping(self):
        from middleware.src.cre.search.retriever import _payload_to_item

        payload = {
            "id": "test-uuid",
            "title": "Ghost in the Shell",
            "type": "movie",
            "watch_status": "watched",
            "rating": 9.0,
            "year_released": 1995,
            "num_episodes_or_pages": 1,
            "genres": ["Sci-Fi"],
            "tags": ["cyberpunk"],
            "associated_entities": [],
            "local_file_location": None,
            "web_link": "https://example.com",
        }
        item = _payload_to_item(payload)
        assert item.id == "test-uuid"
        assert item.title == "Ghost in the Shell"
        assert item.type == "movie"
        assert item.rating == 9.0
        assert item.year_released == 1995
        assert item.genres == ["Sci-Fi"]
        assert item.web_link == "https://example.com"

    def test_missing_optional_fields_use_none(self):
        from middleware.src.cre.search.retriever import _payload_to_item

        item = _payload_to_item({"id": "x", "title": "Minimal"})
        assert item.type is None
        assert item.rating is None
        assert item.year_released is None
        assert item.genres == []

    def test_zero_values_become_none(self):
        from middleware.src.cre.search.retriever import _payload_to_item

        item = _payload_to_item(
            {
                "id": "x",
                "title": "T",
                "rating": 0,
                "year_released": 0,
                "num_episodes_or_pages": 0,
            }
        )
        assert item.rating is None
        assert item.year_released is None

    def test_entity_list_preserved(self):
        from middleware.src.cre.search.retriever import _payload_to_item

        item = _payload_to_item(
            {
                "id": "x",
                "title": "T",
                "associated_entities": ["Satoshi Kon", "MADHOUSE"],
            }
        )
        assert item.associated_entities == ["Satoshi Kon", "MADHOUSE"]


class TestHybridRetriever:
    """Integration tests using real SQLite via cfg fixture."""

    def _make_store_and_retriever(self, cfg, mock_embedder):
        from middleware.src.cre.data.store import SQLiteStore
        from middleware.src.cre.search.retriever import HybridRetriever

        store = SQLiteStore(cfg)
        store.create_collection()
        retriever = HybridRetriever(store, mock_embedder, cfg)
        return store, retriever

    def test_empty_semantic_query_uses_scroll(self, cfg, mock_embedder, sample_items):
        store, retriever = self._make_store_and_retriever(cfg, mock_embedder)
        embedded = mock_embedder.embed_batch(sample_items)
        store.upsert(embedded)
        parsed = ParsedQuery(semantic_query="")
        candidates = retriever.retrieve(parsed, top_k=10)
        assert isinstance(candidates, list)
        assert all(isinstance(c, ScoredCandidate) for c in candidates)

    def test_semantic_query_returns_scored_candidates(self, cfg, mock_embedder, sample_items):
        store, retriever = self._make_store_and_retriever(cfg, mock_embedder)
        embedded = mock_embedder.embed_batch(sample_items)
        store.upsert(embedded)
        parsed = ParsedQuery(semantic_query="cyberpunk philosophical sci-fi")
        candidates = retriever.retrieve(parsed, top_k=3)
        assert isinstance(candidates, list)
        assert all(isinstance(c, ScoredCandidate) for c in candidates)
        assert all(c.rrf_score > 0 for c in candidates)

    def test_results_contain_valid_media_items(self, cfg, mock_embedder, sample_items):
        store, retriever = self._make_store_and_retriever(cfg, mock_embedder)
        embedded = mock_embedder.embed_batch(sample_items)
        store.upsert(embedded)
        candidates = retriever.retrieve(ParsedQuery(semantic_query="sci-fi"), top_k=3)
        for c in candidates:
            assert isinstance(c.item, MediaItem)
            assert c.item.title
            assert c.item.id

    def test_top_k_limits_results(self, cfg, mock_embedder, sample_items):
        store, retriever = self._make_store_and_retriever(cfg, mock_embedder)
        embedded = mock_embedder.embed_batch(sample_items)
        store.upsert(embedded)
        candidates = retriever.retrieve(ParsedQuery(semantic_query="anything"), top_k=2)
        assert len(candidates) <= 2

    def test_empty_collection_returns_empty_list(self, cfg, mock_embedder):
        _, retriever = self._make_store_and_retriever(cfg, mock_embedder)
        candidates = retriever.retrieve(ParsedQuery(semantic_query="test"), top_k=5)
        assert candidates == []

    def test_filter_only_scroll_on_empty_query(self, cfg, mock_embedder, sample_items):
        store, retriever = self._make_store_and_retriever(cfg, mock_embedder)
        embedded = mock_embedder.embed_batch(sample_items)
        store.upsert(embedded)
        parsed = ParsedQuery(semantic_query="")
        candidates = retriever.retrieve(parsed, top_k=10)
        assert len(candidates) == len(sample_items)
        titles = {c.item.title for c in candidates}
        assert "Ghost in the Shell" in titles


# ------------------------------------------------------------------
# Fusion tunables (rrf_k, dense_weight, sparse_weight)
# ------------------------------------------------------------------

# (dense cosine, sparse dot) per row. A ranks (1, 10) and B ranks (4, 4):
# B wins at k=60 (2/64 > 1/61 + 1/70) and A wins at k=1 (1/2 + 1/11 > 2/5).
_LEGS = {
    "A": (0.99, 0.01),
    "B": (0.90, 0.90),
    "f1": (0.97, 0.99),
    "f2": (0.95, 0.98),
    "f3": (0.50, 0.97),
    "f4": (0.40, 0.50),
    "f5": (0.30, 0.40),
    "f6": (0.20, 0.30),
    "f7": (0.10, 0.20),
    "f8": (0.05, 0.10),
}


class _LegStore:
    def fetch_all(self, where_clause="", params=None):
        return [
            {
                "id": name,
                "title": name,
                "dense_vector": [d, (1 - d * d) ** 0.5],
                "sparse_indices": [0],
                "sparse_values": [s],
            }
            for name, (d, s) in _LEGS.items()
        ]


class _UnitEmbedder:
    def embed_dense(self, text):
        return [1.0, 0.0]

    def embed_sparse(self, text):
        return [0], [1.0]


def _order(**overrides) -> list[str]:
    from middleware.src.cre.core.config import Settings
    from middleware.src.cre.search.retriever import HybridRetriever

    cfg = Settings(sqlite_path=":memory:", **overrides)
    r = HybridRetriever(_LegStore(), _UnitEmbedder(), cfg)
    return [c.item.id for c in r.retrieve(ParsedQuery(semantic_query="q"), top_k=len(_LEGS))]


def _rel(order: list[str], a: str, b: str) -> bool:
    return order.index(a) < order.index(b)


class TestFusionSettings:
    def test_default_rrf_k_puts_b_above_a(self):
        assert _rel(_order(), "B", "A")

    def test_rrf_k_changes_fused_order(self):
        assert _rel(_order(rrf_k=1), "A", "B")

    def test_rrf_k_changes_scores(self):
        from middleware.src.cre.core.config import Settings
        from middleware.src.cre.search.retriever import HybridRetriever

        def top_score(k):
            cfg = Settings(sqlite_path=":memory:", rrf_k=k)
            r = HybridRetriever(_LegStore(), _UnitEmbedder(), cfg)
            return r.retrieve(ParsedQuery(semantic_query="q"), top_k=1)[0].rrf_score

        assert top_score(1) > top_score(60)

    def test_sparse_weight_zero_is_dense_only_order(self):
        dense_order = sorted(_LEGS, key=lambda n: _LEGS[n][0], reverse=True)
        assert _order(sparse_weight=0.0) == dense_order
        assert _order(sparse_weight=0.0, fusion_method="dbsf") == dense_order

    def test_dense_weight_zero_is_sparse_only_order(self):
        sparse_order = sorted(_LEGS, key=lambda n: _LEGS[n][1], reverse=True)
        assert _order(dense_weight=0.0) == sparse_order
        assert _order(dense_weight=0.0, fusion_method="dbsf") == sparse_order

    def test_weights_shift_rrf_order(self):
        # A is dense-strong; tripling the dense leg lifts it over B.
        assert _rel(_order(dense_weight=3.0), "A", "B")

    def test_fusion_method_validated_and_case_insensitive(self):
        import pytest
        from pydantic import ValidationError

        from middleware.src.cre.core.config import Settings

        assert Settings(fusion_method="DBSF").fusion_method == "dbsf"
        with pytest.raises(ValidationError):
            Settings(fusion_method="max")


class TestQueryEmbeddingCache:
    def test_repeated_query_is_encoded_once(self, cfg, sample_items):
        from middleware.src.cre.data.store import SQLiteStore
        from middleware.src.cre.search.retriever import HybridRetriever
        from middleware.test.cre.conftest import MockEmbedder

        calls: list[str] = []

        class _Counting(MockEmbedder):
            def embed_dense(self, text):
                calls.append(text)
                return super().embed_dense(text)

        emb = _Counting()
        store = SQLiteStore(cfg)
        store.create_collection()
        store.upsert(emb.embed_batch(sample_items))
        retriever = HybridRetriever(store, emb, cfg.model_copy(update={"query_cache_size": 2}))

        first = retriever.retrieve(ParsedQuery(semantic_query="cyberpunk"), top_k=3)
        again = retriever.retrieve(ParsedQuery(semantic_query="cyberpunk"), top_k=3)
        assert calls == ["cyberpunk"]
        assert [c.item.id for c in again] == [c.item.id for c in first]

        for q in ("a", "b", "cyberpunk"):  # "cyberpunk" was evicted by a, b
            retriever.retrieve(ParsedQuery(semantic_query=q), top_k=1)
        assert calls == ["cyberpunk", "a", "b", "cyberpunk"]
