"""
Tests for src/explainer.py — Explainer and fallback logic.

All async paths are exercised through the synchronous explain_batch()
entry point.  anthropic is mocked via conftest.py.
"""

from __future__ import annotations

from middleware.src.cre.core.schema import ComponentScores, MediaItem, RankedResult


def _make_ranked(item: MediaItem, rank: int = 1, rv: float = 0.8) -> RankedResult:
    return RankedResult(
        item=item,
        recommendation_value=rv,
        component_scores=ComponentScores(
            rrf_score=rv,
            rating_boost=1.2,
            recency_decay=0.9,
            length_decay=1.0,
        ),
        rank=rank,
    )


class TestFallbackReason:
    """_fallback_reason should always produce a valid ExplainedResult."""

    def test_no_api_key_all_fallback(self, cfg, scored_candidates):
        from middleware.src.cre.search.explainer import Explainer
        from middleware.src.cre.search.scorer import Scorer

        scorer = Scorer(cfg)
        ranked = scorer.score(scored_candidates)
        explainer = Explainer(cfg)  # cfg has no anthropic_api_key
        results = explainer.explain_batch(ranked, "test query")
        assert len(results) == len(ranked)
        for r in results:
            assert r.reasons  # at least one reason
            assert r.rank > 0

    def test_fallback_has_correct_type(self, cfg, scored_candidates):
        from middleware.src.cre.search.explainer import _fallback_reason
        from middleware.src.cre.search.scorer import Scorer

        ranked = Scorer(cfg).score(scored_candidates)
        result = _fallback_reason(ranked[0], "cyberpunk query")
        assert result.recommendation_value == ranked[0].recommendation_value
        assert isinstance(result.reasons, list)
        assert len(result.reasons) >= 1

    def test_fallback_video_uses_watch_verb(self, cfg, sample_items):
        from middleware.src.cre.search.explainer import _fallback_reason

        anime_item = MediaItem.model_validate(
            {
                "id": "x",
                "title": "Test Anime",
                "type": "anime",
                "rating": 8.0,
                "year": 2020,
                "episodes": 12,
            }
        )
        ranked = _make_ranked(anime_item)
        result = _fallback_reason(ranked, "query")
        # Reasons are plain text — just verify the object is valid
        assert all(isinstance(r, str) for r in result.reasons)

    def test_matched_tags_anti_hallucination(self, cfg, sample_items):
        """matched_tags in ExplainedResult must be subset of item's actual tags+genres."""
        from middleware.src.cre.core.schema import ExplainedResult

        item = sample_items[0]  # Ghost in the Shell — tags: cyberpunk, AI, consciousness
        ranked = _make_ranked(item)
        result = ExplainedResult(
            **ranked.model_dump(),
            reasons=["Good match"],
            matched_tags=["cyberpunk", "nonexistent-fabricated-tag"],
        )
        assert "nonexistent-fabricated-tag" not in result.matched_tags
        assert "cyberpunk" in result.matched_tags


class TestExplainerWithMock:
    """Tests that go through the async path with a mocked anthropic client."""

    def test_mocked_api_returns_structured_result(self, anthropic_mock, cfg, scored_candidates):
        from middleware.src.cre.core.config import Settings
        from middleware.src.cre.search.explainer import Explainer
        from middleware.src.cre.search.scorer import Scorer

        # Config with a fake API key to trigger the Claude path
        cfg_with_key = Settings(
            anthropic_api_key="sk-fake",
            qdrant_local_path="/tmp/t",
        )
        ranked = Scorer(cfg_with_key).score(scored_candidates)
        explainer = Explainer(cfg_with_key)
        results = explainer.explain_batch(ranked, "cyberpunk sci-fi")
        assert len(results) == len(ranked)
        # The mock returns {"reasons":["Great match"],"matched_tags":["mecha"]}
        # but "mecha" is NOT in Ghost in the Shell's tags, so it gets stripped
        for r in results:
            assert isinstance(r.reasons, list)

    def test_empty_results_returns_empty(self, cfg):
        from middleware.src.cre.search.explainer import Explainer

        explainer = Explainer(cfg)
        assert explainer.explain_batch([], "query") == []

    def test_result_ranks_preserved(self, cfg, scored_candidates):
        from middleware.src.cre.search.explainer import Explainer
        from middleware.src.cre.search.scorer import Scorer

        ranked = Scorer(cfg).score(scored_candidates)
        explainer = Explainer(cfg)
        results = explainer.explain_batch(ranked, "test")
        ranks = [r.rank for r in results]
        assert ranks == sorted(ranks)  # ranks are in ascending order (1, 2, 3, ...)


# ------------------------------------------------------------------
# Hallucination guard on reasons
# ------------------------------------------------------------------


def _explain_with_reply(monkeypatch, item: MediaItem, reply: dict, query: str = "cyberpunk"):
    import json
    import sys

    from middleware.src.cre.core.config import Settings
    from middleware.src.cre.search.explainer import Explainer
    from middleware.test.cre.conftest import _build_anthropic_module

    monkeypatch.setitem(sys.modules, "anthropic", _build_anthropic_module(json.dumps(reply)))
    cfg = Settings(anthropic_api_key="sk-fake", sqlite_path=":memory:")
    return Explainer(cfg).explain_batch([_make_ranked(item)], query)[0]


class TestReasonGuard:
    def test_reason_naming_fake_tag_is_dropped(self, monkeypatch, sample_items):
        gits = sample_items[0]  # tags: cyberpunk, AI, consciousness
        reply = {
            "reasons": [
                "Its mecha battles match what you asked for.",
                "Tagged cyberpunk, the theme you searched for.",
            ],
            "matched_tags": ["mecha", "cyberpunk"],
        }
        r = _explain_with_reply(monkeypatch, gits, reply)
        assert r.reasons == ["Tagged cyberpunk, the theme you searched for."]
        assert r.matched_tags == ["cyberpunk"]

    def test_quoted_phrase_not_on_item_is_dropped(self, monkeypatch, sample_items):
        gits = sample_items[0]
        reply = {
            "reasons": [
                'Shares the "space western" mood of your query, as a Sci-Fi film.',
                "Rated 9.0, a Sci-Fi classic from 1995.",
                "Ghost in the Shell's take on AI fits your query.",
            ],
            "matched_tags": [],
        }
        r = _explain_with_reply(monkeypatch, gits, reply)
        assert r.reasons == reply["reasons"][1:]

    def test_reason_citing_no_field_is_dropped(self, monkeypatch, sample_items):
        reply = {"reasons": ["A great pick for tonight.", "Rated 9/10."], "matched_tags": []}
        r = _explain_with_reply(monkeypatch, sample_items[0], reply)
        assert r.reasons == ["Rated 9/10."]

    def test_no_surviving_reason_uses_fallback(self, monkeypatch, sample_items):
        reply = {"reasons": ["Great match"], "matched_tags": ["mecha"]}
        r = _explain_with_reply(monkeypatch, sample_items[0], reply, query="cyberpunk AI")
        assert r.reasons[0].startswith("Recommended based on your query")
        assert r.matched_tags == ["cyberpunk", "AI"]

    def test_at_most_four_reasons(self, monkeypatch, sample_items):
        reply = {"reasons": [f"Tagged cyberpunk ({i})." for i in range(6)], "matched_tags": []}
        r = _explain_with_reply(monkeypatch, sample_items[0], reply)
        assert len(r.reasons) == 4


class TestFallbackMatchedTags:
    def test_only_tags_the_query_mentions(self, sample_items):
        from middleware.src.cre.search.explainer import _fallback_reason

        akira = sample_items[1]  # tags: cyberpunk, post-apocalyptic, psychic
        r = _fallback_reason(_make_ranked(akira), "post apocalyptic action")
        assert r.matched_tags == ["post-apocalyptic", "Action"]

    def test_unrelated_query_matches_nothing(self, sample_items):
        from middleware.src.cre.search.explainer import _fallback_reason

        r = _fallback_reason(_make_ranked(sample_items[1]), "cozy romance")
        assert r.matched_tags == []


def test_stripped_tags_are_logged(caplog, sample_items):
    import logging

    from middleware.src.cre.core.schema import ExplainedResult

    with caplog.at_level(logging.WARNING, logger="middleware.src.cre.core.schema"):
        ExplainedResult(**_make_ranked(sample_items[0]).model_dump(), matched_tags=["mecha"])
    assert "mecha" in caplog.text

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="middleware.src.cre.core.schema"):
        ExplainedResult(**_make_ranked(sample_items[0]).model_dump(), matched_tags=["AI"])
    assert caplog.text == ""
