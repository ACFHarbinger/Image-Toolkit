"""Unit tests for the Content Recommendation Engine (CRE) service (W0-03 Phase C, #867).

Doubles follow CRE's real signatures (``RecommendationPipeline.run(query)``,
``ExplainedResult``, ``SQLiteStore``) so a facade/engine mismatch fails here.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from middleware.src.cre.core.config import Settings
from middleware.src.cre.core.schema import ComponentScores, ExplainedResult, MediaItem
from middleware.src.cre.data.store import SQLiteStore
from middleware.src.services.base import CommandValidationError
from middleware.src.services.cre import (
    CreService,
    CreServiceProtocol,
    IndexMediaItemCommand,
    RecommendCommand,
    RecommendResult,
)


def _settings(tmp_path: Path) -> Settings:
    # Explicit key=None keeps the query parser offline even if the env has one.
    return Settings(sqlite_path=str(tmp_path / "rec_engine.db"), anthropic_api_key=None)


def _explained(item_id: str, title: str, media_type: str, value: float, reasons: list[str]) -> ExplainedResult:
    return ExplainedResult(
        item=MediaItem(id=item_id, title=title, type=media_type),
        recommendation_value=value,
        component_scores=ComponentScores(rrf_score=value, rating_boost=0.0, recency_decay=1.0, length_decay=1.0),
        rank=1,
        reasons=reasons,
    )


class _PipelineDouble:
    """Same signature as ``RecommendationPipeline.run``: no ``user_id``."""

    def __init__(self, results: list[ExplainedResult]) -> None:
        self.results = results
        self.queries: list[str] = []

    def run(self, query: str) -> list[ExplainedResult]:
        self.queries.append(query)
        return self.results


class _EmbedderDouble:
    """Deterministic stand-in for BGE-M3: no model download in tests."""

    def embed_dense(self, text: str) -> list[float]:
        return [float(text.count(ch)) for ch in "aeiou"] + [1.0]

    def embed_sparse(self, text: str) -> tuple[list[int], list[float]]:
        words = sorted({w.lower() for w in text.split()})
        return [sum(map(ord, w)) % 10_000 for w in words], [1.0] * len(words)


class _InsertOnlyStore:
    def __init__(self) -> None:
        self.insert_called = False

    def insert_item(self, **kwargs: object) -> None:
        self.insert_called = True


class _UnavailableEmbedder:
    def embed_dense(self, text: str) -> list[float]:
        raise RuntimeError("FlagEmbedding is not installed")

    def embed_sparse(self, text: str) -> tuple[list[int], list[float]]:
        raise RuntimeError("FlagEmbedding is not installed")


def test_cre_protocol_conformance() -> None:
    service = CreService()
    assert isinstance(service, CreServiceProtocol)


def test_cre_command_immutability() -> None:
    cmd = RecommendCommand(query="cyberpunk anime")
    with pytest.raises(dataclasses.FrozenInstanceError):
        cmd.query = "fantasy"  # type: ignore[misc]

    res = RecommendResult(success=True)
    with pytest.raises(dataclasses.FrozenInstanceError):
        res.success = False  # type: ignore[misc]


def test_recommend_validation() -> None:
    service = CreService()
    with pytest.raises(CommandValidationError):
        service.recommend(RecommendCommand(query=""))


def test_recommend_maps_explained_results() -> None:
    pipeline = _PipelineDouble(
        [_explained("item-101", "Ghost in the Shell", "anime", 0.94, ["Cyberpunk themes", "High rating"])]
    )
    result = CreService(pipeline=pipeline).recommend(RecommendCommand(query="cyberpunk", user_id="user-1", top_k=5))

    assert result.success is True, result.error
    assert pipeline.queries == ["cyberpunk"]
    assert result.total_found == 1
    item = result.items[0]
    assert (item.item_id, item.title, item.media_type) == ("item-101", "Ghost in the Shell", "anime")
    assert item.score == pytest.approx(0.94)
    assert item.explanation == "Cyberpunk themes; High rating"


def test_recommend_honours_media_types_and_top_k() -> None:
    pipeline = _PipelineDouble(
        [
            _explained("a", "Akira", "movie", 0.9, []),
            _explained("b", "Berserk", "manga", 0.8, []),
            _explained("c", "Cowboy Bebop", "anime", 0.7, []),
            _explained("d", "Dorohedoro", "anime", 0.6, []),
        ]
    )
    result = CreService(pipeline=pipeline).recommend(
        RecommendCommand(query="classic", media_types=("anime", "movie"), top_k=2)
    )
    assert [i.item_id for i in result.items] == ["a", "c"]
    assert result.items[0].explanation is None


def test_recommend_result_without_item_fails() -> None:
    class _BarePipeline:
        def run(self, query: str) -> list[object]:
            return [object()]

    result = CreService(pipeline=_BarePipeline()).recommend(RecommendCommand(query="cyberpunk"))
    assert result.success is False
    assert result.items == ()


def test_recommend_pipeline_unavailable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import middleware.src.cre.search.pipeline as pipeline_mod

    def _broken(**kwargs: object) -> None:
        raise RuntimeError("no store")

    monkeypatch.setattr(pipeline_mod, "RecommendationPipeline", _broken)
    result = CreService(settings=_settings(tmp_path)).recommend(RecommendCommand(query="cyberpunk"))
    assert result.success is False
    assert "unavailable" in (result.error or "")


def test_index_item_validation() -> None:
    service = CreService()
    with pytest.raises(CommandValidationError):
        service.index_item(IndexMediaItemCommand(item_id="", title="Test"))
    with pytest.raises(CommandValidationError):
        service.index_item(IndexMediaItemCommand(item_id="1", title=""))


def test_index_item_writes_to_the_cre_store(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    service = CreService(settings=settings, embedder=_EmbedderDouble())
    result = service.index_item(
        IndexMediaItemCommand(
            item_id="m-42",
            title="Steins;Gate",
            media_type="anime",
            description="Time travel mystery",
            tags=("sci-fi", "thriller"),
        )
    )
    assert result.success is True, result.error

    rows = SQLiteStore(settings).fetch_all("id = ?", ["m-42"])
    assert len(rows) == 1
    row = rows[0]
    assert (row["title"], row["type"], row["tags"]) == ("Steins;Gate", "anime", ["sci-fi", "thriller"])
    assert row["dense_vector"] == _EmbedderDouble().embed_dense("Time travel mystery")
    assert row["sparse_indices"]


def test_index_then_recommend_round_trip(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import middleware.src.cre.search.pipeline as pipeline_mod

    monkeypatch.setattr(pipeline_mod, "Embedder", lambda *_args, **_kwargs: _EmbedderDouble())
    service = CreService(settings=_settings(tmp_path), embedder=_EmbedderDouble())
    for item_id, title in (("m-1", "Steins;Gate"), ("m-2", "Erased")):
        assert service.index_item(IndexMediaItemCommand(item_id=item_id, title=title, media_type="anime")).success

    result = service.recommend(RecommendCommand(query="time travel", top_k=5))
    assert result.success is True, result.error
    assert {i.item_id for i in result.items} == {"m-1", "m-2"}
    assert {i.title for i in result.items} == {"Steins;Gate", "Erased"}


def test_index_item_without_upsert_fails() -> None:
    store = _InsertOnlyStore()
    result = CreService(store=store, embedder=_EmbedderDouble()).index_item(
        IndexMediaItemCommand(item_id="m-42", title="Steins;Gate")
    )
    assert result.success is False
    assert result.error
    assert store.insert_called is False


def test_index_item_fails_without_an_embedder(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    result = CreService(settings=settings, embedder=_UnavailableEmbedder()).index_item(
        IndexMediaItemCommand(item_id="m-1", title="Test")
    )
    assert result.success is False
    assert "FlagEmbedding" in (result.error or "")
    assert SQLiteStore(settings).fetch_all() == []


def test_default_store_is_the_qt_rec_engine_db(monkeypatch: pytest.MonkeyPatch) -> None:
    from middleware.src.constants import IMAGE_TOOLKIT_DIR

    monkeypatch.delenv("SQLITE_PATH", raising=False)
    assert CreService()._get_settings().sqlite_path == str(IMAGE_TOOLKIT_DIR / "rec_engine.db")
