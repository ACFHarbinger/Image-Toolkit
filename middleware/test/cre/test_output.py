"""
Tests for src/output.py — print_table and to_json renderers.

Uses scored_candidates from conftest.py fed through the real Scorer.
"""

from __future__ import annotations

import json

from middleware.src.cre.core.schema import ComponentScores, ExplainedResult, MediaItem


def _make_explained(item: MediaItem, rank: int, rv: float, reasons=None, matched_tags=None) -> ExplainedResult:
    return ExplainedResult(
        item=item,
        recommendation_value=rv,
        component_scores=ComponentScores(
            rrf_score=rv,
            rating_boost=1.2,
            recency_decay=0.9,
            length_decay=1.0,
        ),
        rank=rank,
        reasons=reasons or ["Matches the query well."],
        matched_tags=matched_tags or [],
    )


class TestToJson:
    def test_returns_valid_json_string(self, cfg, scored_candidates):
        from middleware.src.cre.cli.output import to_json
        from middleware.src.cre.search.scorer import Scorer

        ranked = Scorer(cfg).score(scored_candidates)
        explained = [ExplainedResult(**r.model_dump(), reasons=["test"], matched_tags=[]) for r in ranked]
        raw = to_json(explained)
        data = json.loads(raw)
        assert isinstance(data, list)
        assert len(data) == len(explained)

    def test_json_contains_required_keys(self, cfg, scored_candidates):
        from middleware.src.cre.cli.output import to_json
        from middleware.src.cre.search.scorer import Scorer

        ranked = Scorer(cfg).score(scored_candidates[:1])
        explained = [ExplainedResult(**r.model_dump(), reasons=["r"], matched_tags=[]) for r in ranked]
        data = json.loads(to_json(explained))
        row = data[0]
        for key in (
            "rank",
            "title",
            "type",
            "year",
            "rating",
            "recommendation_value",
            "component_scores",
            "reasons",
            "matched_tags",
            "genres",
            "tags",
        ):
            assert key in row, f"Missing key: {key}"

    def test_json_component_scores_nested(self, cfg, scored_candidates):
        from middleware.src.cre.cli.output import to_json
        from middleware.src.cre.search.scorer import Scorer

        ranked = Scorer(cfg).score(scored_candidates[:1])
        explained = [ExplainedResult(**r.model_dump(), reasons=[], matched_tags=[]) for r in ranked]
        data = json.loads(to_json(explained))
        cs = data[0]["component_scores"]
        assert "rrf_score" in cs
        assert "rating_boost" in cs
        assert "recency_decay" in cs
        assert "length_decay" in cs

    def test_empty_results_returns_empty_json_array(self):
        from middleware.src.cre.cli.output import to_json

        assert to_json([]) == "[]"

    def test_indent_parameter(self, cfg, scored_candidates):
        from middleware.src.cre.cli.output import to_json
        from middleware.src.cre.search.scorer import Scorer

        ranked = Scorer(cfg).score(scored_candidates[:1])
        explained = [ExplainedResult(**r.model_dump(), reasons=[], matched_tags=[]) for r in ranked]
        compact = to_json(explained, indent=None)
        pretty = to_json(explained, indent=4)
        assert len(pretty) > len(compact)


class TestPrintTable:
    """Tests that print_table runs without errors and produces output."""

    def test_prints_without_error(self, capsys, cfg, scored_candidates):
        from middleware.src.cre.cli.output import print_table
        from middleware.src.cre.search.scorer import Scorer

        ranked = Scorer(cfg).score(scored_candidates)
        explained = [ExplainedResult(**r.model_dump(), reasons=["match"], matched_tags=["cyberpunk"]) for r in ranked]
        print_table(explained)  # should not raise

    def test_empty_results_does_not_crash(self, capsys):
        from middleware.src.cre.cli.output import print_table

        print_table([])  # should not raise

    def test_handles_missing_links(self, cfg, sample_items):
        from middleware.src.cre.cli.output import print_table

        item = MediaItem.model_validate(
            {
                "id": "x",
                "title": "No Links",
                "type": "anime",
                "rating": 7.0,
                "year": 2010,
                "episodes": 12,
            }
        )
        explained = [_make_explained(item, rank=1, rv=0.7)]
        print_table(explained)  # should not raise on missing web_link/local_file

    def test_score_bar_bounds(self):
        from middleware.src.cre.cli.output import _score_bar

        bar = _score_bar(0.0)
        assert "█" not in bar
        bar = _score_bar(1.0)
        assert "░" not in bar

    def test_type_badge_unknown_type(self):
        from middleware.src.cre.cli.output import _type_badge

        badge = _type_badge("unknown_type")
        assert badge.plain == "UNKNOWN_TYPE"

    def test_type_badge_known_types(self):
        from middleware.src.cre.cli.output import _type_badge

        for t in ("anime", "movie", "book", "manga", "show", "paper"):
            badge = _type_badge(t)
            assert badge.plain == t.upper()


class TestJsonTableParity:
    def _row(self, cfg, scored_candidates) -> dict:
        from middleware.src.cre.cli.output import to_json
        from middleware.src.cre.search.scorer import Scorer

        ranked = Scorer(cfg).score(scored_candidates[:1])
        explained = [ExplainedResult(**r.model_dump(), reasons=["r"]) for r in ranked]
        return json.loads(to_json(explained))[0]

    def test_every_table_column_has_json_keys(self, cfg, scored_candidates):
        from middleware.src.cre.cli.output import TABLE_COLUMNS

        row = self._row(cfg, scored_candidates)
        for header, keys, _ in TABLE_COLUMNS:
            missing = [k for k in keys if k not in row]
            assert not missing, f"table column {header!r} has no JSON key {missing}"

    def test_printed_headers_come_from_table_columns(self, monkeypatch, cfg, scored_candidates):
        from rich.console import Console

        from middleware.src.cre.cli import output
        from middleware.src.cre.search.scorer import Scorer

        # Rich falls back to 80 columns on TERM=dumb unless the height is fixed as well.
        rec = Console(record=True, width=200, height=50)
        monkeypatch.setattr(output, "console", rec)
        ranked = Scorer(cfg).score(scored_candidates[:1])
        output.print_table([ExplainedResult(**r.model_dump()) for r in ranked])
        header_line = rec.export_text().splitlines()[1]
        assert [h for h, _, _ in output.TABLE_COLUMNS] == [c.strip() for c in header_line.split("┃")[1:-1]]

    def test_id_and_entities_present(self, cfg, scored_candidates):
        row = self._row(cfg, scored_candidates)
        assert row["id"] == scored_candidates[0].item.id
        assert row["associated_entities"] == scored_candidates[0].item.associated_entities

    def test_component_scores_explain_the_value(self, cfg, scored_candidates):
        from middleware.src.cre.core.schema import HistoryProfile
        from middleware.src.cre.search.scorer import Scorer

        profile = HistoryProfile(preferred_tags=frozenset({"cyberpunk"}), item_count=1)
        r = Scorer(cfg).score(scored_candidates[:1], history_profile=profile)[0]
        cs = r.component_scores
        assert cs.history_boost > 1.0
        product = cs.rrf_score * cs.rating_boost * cs.recency_decay * cs.length_decay * cs.history_boost
        assert abs(product - r.recommendation_value) < 1e-3 * r.recommendation_value

    def test_footer_formula_includes_history(self, monkeypatch, cfg, scored_candidates):
        from rich.console import Console

        from middleware.src.cre.cli import output
        from middleware.src.cre.search.scorer import Scorer

        # Rich falls back to 80 columns on TERM=dumb unless the height is fixed as well.
        rec = Console(record=True, width=200, height=50)
        monkeypatch.setattr(output, "console", rec)
        ranked = Scorer(cfg).score(scored_candidates[:1])
        output.print_table([ExplainedResult(**r.model_dump()) for r in ranked])
        assert "× history_boost" in rec.export_text()
