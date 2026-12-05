"""CLI contract: --help coverage, --json output and exit codes. No model loads."""

from __future__ import annotations

import importlib
import json
import tomllib
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from middleware.src.cre.cli.cli import cli
from middleware.src.cre.cli.exit_codes import ExitCode
from middleware.test.cre.conftest import MockEmbedder

_ITEMS = [
    {"id": "id-1", "title": "Ghost in the Shell", "type": "movie", "rating": 9.0, "year": 1995, "tags": "cyberpunk"},
    {"id": "id-2", "title": "Akira", "type": "movie", "year": 1988, "tags": "cyberpunk, psychic"},
    {"id": "id-3", "title": "Monster", "type": "anime", "year": 2004, "episodes": 74},
]


@pytest.fixture
def env(tmp_path, monkeypatch):
    from middleware.src.cre.core import config
    from middleware.src.cre.data import ingest as ingest_mod
    from middleware.src.cre.search import pipeline as pipeline_mod

    cfg = config.Settings(anthropic_api_key=None, sqlite_path=str(tmp_path / "rec.db"))
    monkeypatch.setattr(config, "_settings", cfg)
    monkeypatch.setattr(ingest_mod, "Embedder", lambda *a, **k: MockEmbedder())
    monkeypatch.setattr(pipeline_mod, "Embedder", lambda *a, **k: MockEmbedder())
    items = tmp_path / "items.json"
    items.write_text(json.dumps(_ITEMS), encoding="utf-8")
    return tmp_path, items


def _run(*args: str):
    return CliRunner().invoke(cli, list(args), catch_exceptions=False)


def _ingested(items: Path) -> None:
    assert _run("ingest", "-i", str(items)).exit_code == 0


# ------------------------------------------------------------------
# --help
# ------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(cli.commands))
def test_help_documents_every_option(name):
    cmd = cli.commands[name]
    out = _run(name, "--help").output
    for p in cmd.params:
        if isinstance(p, click.Option):
            assert p.help, f"{name} {p.opts} has no help text"
            for opt in p.opts:
                assert opt in out, f"{name} --help does not list {opt}"


@pytest.mark.parametrize("name", ["ingest", "sync", "export", "delete", "info", "query"])
def test_every_command_has_json(name):
    assert "--json" in _run(name, "--help").output


def test_recommend_console_script_is_registered():
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    target = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["scripts"]["recommend"]
    module, attr = target.split(":")
    assert getattr(importlib.import_module(module), attr) is cli


# ------------------------------------------------------------------
# ingest / sync / export
# ------------------------------------------------------------------


def test_ingest_json_summary(env):
    _, items = env
    res = _run("ingest", "-i", str(items), "--json")
    assert res.exit_code == ExitCode.OK
    assert json.loads(res.stdout) == {"ingested": 3, "embedded": 3, "unchanged": 0, "skipped": 0, "total": 3}


def test_ingest_bad_json_file_exits_2(env):
    tmp, _ = env
    bad = tmp / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    res = _run("ingest", "-i", str(bad), "--json")
    assert res.exit_code == ExitCode.BAD_INPUT
    assert json.loads(res.stdout)["exit_code"] == 2


def test_ingest_no_valid_items_exits_2(env):
    tmp, _ = env
    bad = tmp / "invalid.json"
    bad.write_text(json.dumps([{"title": "no id"}]), encoding="utf-8")
    assert _run("ingest", "-i", str(bad)).exit_code == ExitCode.BAD_INPUT


def test_sync_json_summary(env):
    _, items = env
    _ingested(items)
    res = _run("sync", "-i", str(items), "--json")
    assert res.exit_code == ExitCode.OK
    assert json.loads(res.stdout) == {"synced": 3, "embedded": 0, "unchanged": 3, "skipped": 0, "total": 3}


def test_batch_size_defaults_to_setting(env, monkeypatch):
    from middleware.src.cre.data import ingest as ingest_mod

    seen = []

    class _Spy(MockEmbedder):
        def embed_batch(self, items, batch_size=32, progress_callback=None):
            seen.append(batch_size)
            return super().embed_batch(items, batch_size, progress_callback)

    monkeypatch.setattr(ingest_mod, "Embedder", lambda *a, **k: _Spy())
    from middleware.src.cre.core import config

    monkeypatch.setattr(config._settings, "batch_size", 7)
    tmp, items = env
    _run("ingest", "-i", str(items))
    new = tmp / "new.json"
    new.write_text(json.dumps([{"id": "id-4", "title": "Paprika"}]), encoding="utf-8")
    _run("sync", "-i", str(new), "-b", "2")
    assert seen == [7, 2]


def test_export_json_summary(env):
    tmp, items = env
    _ingested(items)
    dest = tmp / "out" / "backup.json"
    res = _run("export", "-o", str(dest), "--json")
    assert res.exit_code == ExitCode.OK
    assert json.loads(res.stdout) == {"exported": 3, "output": str(dest)}
    assert len(json.loads(dest.read_text(encoding="utf-8"))) == 3


# ------------------------------------------------------------------
# delete / info
# ------------------------------------------------------------------


def test_delete_existing_and_missing(env):
    _, items = env
    _ingested(items)
    res = _run("delete", "id-1", "--yes", "--json")
    assert res.exit_code == ExitCode.OK
    assert json.loads(res.stdout) == {"id": "id-1", "deleted": True}

    res = _run("delete", "id-1", "--yes", "--json")
    assert res.exit_code == ExitCode.EMPTY
    assert json.loads(res.stdout) == {"id": "id-1", "deleted": False}
    assert _run("delete", "id-1", "--yes").exit_code == ExitCode.EMPTY


def test_info_json_hides_api_key(env, monkeypatch):
    from middleware.src.cre.core import config

    _, items = env
    _ingested(items)
    monkeypatch.setattr(config._settings, "anthropic_api_key", "sk-secret")
    res = _run("info", "--json")
    assert res.exit_code == ExitCode.OK
    data = json.loads(res.stdout)
    assert data["items"] == 3
    assert data["settings"]["rrf_k"] == 60
    assert data["anthropic_api_key_set"] is True
    assert "sk-secret" not in res.stdout


def test_info_store_error_exits_3(env, monkeypatch):
    from middleware.src.cre.data import store

    def boom(self):
        raise RuntimeError("disk gone")

    monkeypatch.setattr(store.SQLiteStore, "collection_info", boom)
    res = _run("info", "--json")
    assert res.exit_code == ExitCode.STORE_ERROR
    assert json.loads(res.stdout) == {"error": "disk gone", "exit_code": 3}


# ------------------------------------------------------------------
# query
# ------------------------------------------------------------------


def test_query_json_and_format_json_match(env):
    _, items = env
    _ingested(items)
    a = _run("query", "cyberpunk movies", "--json", "--no-explain")
    b = _run("query", "cyberpunk movies", "--format", "json", "--no-explain")
    assert a.exit_code == b.exit_code == ExitCode.OK
    rows = json.loads(a.stdout)
    assert rows == json.loads(b.stdout)
    assert {r["id"] for r in rows} == {"id-1", "id-2"}  # rule-based type=movie filter
    assert all("history_boost" in r["component_scores"] for r in rows)


def test_query_no_results_exits_1(env):
    _, items = env
    _ingested(items)
    res = _run("query", "books from 1999", "--json", "--no-explain")
    assert res.exit_code == ExitCode.EMPTY
    assert json.loads(res.stdout) == []
    assert _run("query", "books from 1999", "--no-explain").exit_code == ExitCode.EMPTY


def test_query_without_store_exits_3(env):
    res = _run("query", "anything", "--json", "--no-explain")
    assert res.exit_code == ExitCode.STORE_ERROR
    assert "error" in json.loads(res.stdout)


def test_query_empty_text_exits_2(env):
    assert _run("query", "  ").exit_code == ExitCode.BAD_INPUT


def test_usage_error_exits_2(env):
    assert CliRunner().invoke(cli, ["query", "x", "--top-k", "0"]).exit_code == ExitCode.BAD_INPUT
