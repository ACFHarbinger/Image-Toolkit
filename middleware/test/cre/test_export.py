"""Export round-trip: ingest -> export -> load_and_validate gives the same items."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from rich.console import Console

from middleware.src.cre.cli.cli import cli
from middleware.src.cre.data.ingest import load_and_validate
from middleware.test.cre.conftest import MockEmbedder

_DATA = Path(__file__).resolve().parents[3] / "data" / "cre"

# Fields sample.json lacks: abstract, volumes, local_file, extra keys, rating 0.
_EXTRA_ITEMS = [
    {
        "id": "p-1",
        "title": "Attention Is All You Need",
        "type": "paper",
        "year": 2017,
        "rating": 0.0,
        "abstract": "The Transformer, based solely on attention.",
        "local_file": "/papers/attention.pdf",
        "source": "arxiv",
        "note": None,
        "citations": [1, 2],
    },
    {"id": "m-1", "title": "Berserk", "type": "manga", "volumes": 41, "tags": "dark fantasy"},
]


def _quiet() -> Console:
    return Console(file=io.StringIO())


@pytest.fixture
def env(tmp_path, monkeypatch):
    from middleware.src.cre.core import config
    from middleware.src.cre.data import ingest as ingest_mod

    cfg = config.Settings(anthropic_api_key=None, sqlite_path=str(tmp_path / "rec.db"))
    monkeypatch.setattr(config, "_settings", cfg)
    monkeypatch.setattr(ingest_mod, "Embedder", lambda *a, **k: MockEmbedder())
    return tmp_path


def _input_file(tmp_path: Path) -> Path:
    raw = json.loads((_DATA / "sample.json").read_text(encoding="utf-8"))
    raw += json.loads((_DATA / "sample_books.json").read_text(encoding="utf-8"))
    path = tmp_path / "input.json"
    path.write_text(json.dumps(raw + _EXTRA_ITEMS), encoding="utf-8")
    return path


def _dumps(path: Path) -> dict[str, dict]:
    items, skipped = load_and_validate(path, _quiet())
    assert skipped == []
    return {i.id: i.model_dump() for i in items}


def test_cli_round_trip_is_lossless(env):
    src = _input_file(env)
    runner = CliRunner()
    assert runner.invoke(cli, ["ingest", "-i", str(src)], catch_exceptions=False).exit_code == 0
    out = env / "backup.json"
    res = runner.invoke(cli, ["export", "-o", str(out), "--json"], catch_exceptions=False)
    assert res.exit_code == 0
    assert json.loads(res.stdout)["exported"] == 17

    assert _dumps(out) == _dumps(src)
    exported = {r["id"]: r for r in json.loads(out.read_text(encoding="utf-8"))}
    # input-schema keys, not column names
    assert {"status", "year", "episodes", "review"} <= exported["00000000-0000-0000-0000-000000000001"].keys()
    assert "watch_status" not in exported["00000000-0000-0000-0000-000000000001"]
    assert exported["p-1"]["source"] == "arxiv" and exported["p-1"]["local_file"] == "/papers/attention.pdf"


def test_export_has_no_fixed_cap_and_honours_limit(env, mock_embedder):
    from middleware.src.cre.core.config import get_settings
    from middleware.src.cre.core.schema import MediaItem
    from middleware.src.cre.data.export import export_items
    from middleware.src.cre.data.store import SQLiteStore

    store = SQLiteStore(get_settings())
    store.create_collection()
    store.upsert(mock_embedder.embed_batch([MediaItem(id=f"id-{i:04d}", title=f"T{i}") for i in range(1203)]))
    assert len(export_items(store)) == 1203
    assert len(export_items(store, limit=5)) == 5


def test_store_option_reads_another_file(env, mock_embedder, sample_items):
    from middleware.src.cre.core.config import Settings
    from middleware.src.cre.data.store import SQLiteStore

    other = env / "other.db"
    store = SQLiteStore(Settings(sqlite_path=str(other)))
    store.create_collection()
    store.upsert(mock_embedder.embed_batch(sample_items))
    store.close()

    out = env / "o.json"
    res = CliRunner().invoke(cli, ["export", "-o", str(out), "--store", str(other), "--json"], catch_exceptions=False)
    assert json.loads(res.stdout)["exported"] == 3
    missing = CliRunner().invoke(cli, ["export", "-o", str(out), "--store", str(env / "typo.db")])
    assert missing.exit_code == 2
    assert not (env / "typo.db").exists()


def test_encrypted_store_round_trip(tmp_path, mock_embedder):
    backend = pytest.importorskip("backend")
    from middleware.src.cre.data.export import export_items
    from middleware.src.cre.data.store import EncryptedSQLiteStore

    src = _input_file(tmp_path)
    db = backend.database.Database(str(tmp_path / "lib.db"), "pw", "salt")
    try:
        store = EncryptedSQLiteStore(db)
        store.create_collection()
        items, _ = load_and_validate(src, _quiet())
        store.upsert(mock_embedder.embed_batch(items))
        out = tmp_path / "enc.json"
        out.write_text(json.dumps(export_items(store)), encoding="utf-8")
    finally:
        db.close()
    assert _dumps(out) == _dumps(src)
