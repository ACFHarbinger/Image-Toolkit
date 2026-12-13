"""ingest / sync input handling: per-field errors, bad files, dedup, embedding cache."""

from __future__ import annotations

import io
import json

import pytest
from click.testing import CliRunner
from rich.console import Console

from middleware.src.cre.cli.cli import cli
from middleware.src.cre.cli.exit_codes import ExitCode
from middleware.test.cre.conftest import MockEmbedder

_GOOD = [
    {"id": "id-1", "title": "Ghost in the Shell", "type": "movie", "rating": 9.0, "review": "Philosophical."},
    {"id": "id-2", "title": "Akira", "type": "movie", "year": 1988},
]


class _CountingEmbedder(MockEmbedder):
    embedded: list[str] = []

    def embed_batch(self, items, batch_size=32, progress_callback=None):
        type(self).embedded.extend(i.id for i in items)
        return super().embed_batch(items, batch_size, progress_callback)


@pytest.fixture
def env(tmp_path, monkeypatch):
    from middleware.src.cre.core import config
    from middleware.src.cre.data import ingest as ingest_mod

    cfg = config.Settings(anthropic_api_key=None, sqlite_path=str(tmp_path / "rec.db"))
    monkeypatch.setattr(config, "_settings", cfg)
    _CountingEmbedder.embedded = []
    monkeypatch.setattr(ingest_mod, "Embedder", lambda *a, **k: _CountingEmbedder())
    return tmp_path


def _write(tmp_path, name, data) -> str:
    p = tmp_path / name
    p.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return str(p)


def _run(*args: str):
    return CliRunner().invoke(cli, list(args), catch_exceptions=False)


@pytest.mark.parametrize("cmd", ["ingest", "sync"])
def test_bad_record_names_the_field(env, cmd):
    path = _write(env, "items.json", [*_GOOD, {"id": "bad-1", "title": "Bad", "rating": 42}])
    res = _run(cmd, "-i", path)
    assert res.exit_code == ExitCode.OK
    assert "Skipping item 2 (id=bad-1)" in res.output
    assert "rating: Input should be less than or equal to 10" in res.output
    assert "(got 42)" in res.output


def test_bracketed_input_survives_rich_markup(env):
    path = _write(env, "items.json", [*_GOOD, {"id": "x", "title": "T", "genres": ["a"], "year": "[soon]"}])
    res = _run("ingest", "-i", path)
    assert "year: Input should be a valid integer" in res.output
    assert "'[soon]'" in res.output


@pytest.mark.parametrize(
    ("content", "needle"),
    [
        ("[{not json", "invalid JSON at line 1, column 3"),
        ('{"id": "x"}', "must be a JSON array of items, got dict"),
    ],
)
def test_malformed_file_exits_2_without_traceback(env, content, needle):
    res = _run("ingest", "-i", _write(env, "bad.json", content))
    assert res.exit_code == ExitCode.BAD_INPUT
    assert "Traceback" not in res.output
    assert needle in res.output.replace("\n", "")


def test_unreadable_file_exits_2(env):
    path = env / "dir.json"
    path.mkdir()
    res = _run("sync", "-i", str(path))
    assert res.exit_code == ExitCode.BAD_INPUT
    assert "Traceback" not in res.output


def test_valid_file(env):
    res = _run("ingest", "-i", _write(env, "items.json", _GOOD), "--json")
    assert res.exit_code == ExitCode.OK
    assert json.loads(res.stdout)["ingested"] == 2


def test_duplicate_id_keeps_last_and_warns(env, tmp_path):
    from middleware.src.cre.data.ingest import load_and_validate

    path = _write(env, "dup.json", [{"id": "d", "title": "First"}, _GOOD[0], {"id": "d", "title": "Second"}])
    res = _run("ingest", "-i", path, "--json")
    assert json.loads(res.stdout)["ingested"] == 2
    assert "Duplicate id d at items 0 and 2; keeping item 2" in res.stderr

    items, _ = load_and_validate(tmp_path / "dup.json", Console(file=io.StringIO()))
    assert [(i.id, i.title) for i in items] == [("id-1", "Ghost in the Shell"), ("d", "Second")]


# ------------------------------------------------------------------
# embedding cache
# ------------------------------------------------------------------


def test_reingest_embeds_only_changed_items(env):
    path = _write(env, "items.json", _GOOD)
    _run("ingest", "-i", path)
    assert sorted(_CountingEmbedder.embedded) == ["id-1", "id-2"]

    _CountingEmbedder.embedded = []
    edited = [{**_GOOD[0], "review": "Rewritten review."}, {**_GOOD[1], "rating": 7.5}]
    res = _run("sync", "-i", _write(env, "items.json", edited), "--json")
    summary = json.loads(res.stdout)
    assert (summary["synced"], summary["embedded"], summary["unchanged"]) == (2, 1, 1)
    assert _CountingEmbedder.embedded == ["id-1"]

    from middleware.src.cre.core.config import get_settings
    from middleware.src.cre.data.store import SQLiteStore

    rows = {r["id"]: r for r in SQLiteStore(get_settings()).fetch_filtered()}
    assert rows["id-2"]["rating"] == 7.5  # metadata refreshed without re-embedding
    assert rows["id-1"]["review_notes"] == "Rewritten review."


def test_reset_re_embeds_everything(env):
    path = _write(env, "items.json", _GOOD)
    _run("ingest", "-i", path)
    _CountingEmbedder.embedded = []
    _run("ingest", "-i", path, "--reset")
    assert sorted(_CountingEmbedder.embedded) == ["id-1", "id-2"]


def test_changed_embed_model_re_embeds(env, monkeypatch):
    from middleware.src.cre.core import config

    path = _write(env, "items.json", _GOOD)
    _run("ingest", "-i", path)
    _CountingEmbedder.embedded = []
    monkeypatch.setattr(config._settings, "embed_model", "other/model")
    _run("sync", "-i", path)
    assert sorted(_CountingEmbedder.embedded) == ["id-1", "id-2"]
