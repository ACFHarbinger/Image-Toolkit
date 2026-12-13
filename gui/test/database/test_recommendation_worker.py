"""RecommendationWorker and the listings embedding worker run on the in-tree
CRE (``middleware.src.cre``), with no ``sys.path`` changes and no model load.
"""

from __future__ import annotations

import sys
import zlib

import pytest
from middleware.src.cre.core.schema import EmbeddedItem

_DIM = 64

_ENTRIES = [
    {
        "id": "11111111-0000-4000-8000-000000000001",
        "title": "Cowboy Bebop",
        "type": "Anime",
        "status": "Completed",
        "personal_rating": 9,
        "genres": "Sci-Fi, Action",
        "tags": "space, bounty hunters",
        "review": "space cowboys chase bounty heads across the solar system",
    },
    {
        "id": "11111111-0000-4000-8000-000000000002",
        "title": "Monster",
        "type": "Anime",
        "genres": "Thriller",
        "tags": "doctor, serial killer",
        "review": "a surgeon hunts the serial killer he once saved",
    },
    {
        "id": "11111111-0000-4000-8000-000000000003",
        "title": "Dune",
        "type": "Book",
        "genres": "Sci-Fi",
        "tags": "desert, politics",
        "review": "desert planet politics and spice",
    },
]
_IDS = {e["id"] for e in _ENTRIES}


def _vec(text: str) -> list[float]:
    """Bag of words hashed into _DIM buckets: shared words give cosine > 0."""
    v = [0.0] * _DIM
    for tok in text.lower().replace(",", " ").replace(".", " ").split():
        v[zlib.crc32(tok.encode()) % _DIM] += 1.0
    return v


def _sparse(text: str) -> tuple[list[int], list[float]]:
    v = _vec(text)
    idx = [i for i, x in enumerate(v) if x]
    return idx, [v[i] for i in idx]


class _FakeEmbedder:
    """Stands in for the BGE-M3 Embedder; records every batch it embeds."""

    batches: list[list[str]] = []

    def __init__(self, *_args, **_kwargs):
        pass

    def embed_dense(self, text: str) -> list[float]:
        return _vec(text)

    def embed_sparse(self, text: str) -> tuple[list[int], list[float]]:
        return _sparse(text)

    def embed_batch(self, items, batch_size=32, progress_callback=None):
        _FakeEmbedder.batches.append([it.id for it in items])
        out = []
        for it in items:
            idx, val = _sparse(it.sparse_text)
            out.append(
                EmbeddedItem(
                    item=it,
                    dense_vector=_vec(it.dense_text),
                    sparse_indices=idx,
                    sparse_values=val,
                )
            )
        if progress_callback:
            progress_callback(len(items), len(items))
        return out


@pytest.fixture(autouse=True)
def _restore_sys_path(monkeypatch):
    # Undo any sys.path insert per test so each sys.path check sees its own.
    monkeypatch.setattr(sys, "path", list(sys.path))


@pytest.fixture
def fake_embedder(monkeypatch):
    from middleware.src.cre.data import embedder as embedder_mod

    _FakeEmbedder.batches = []
    monkeypatch.setattr(embedder_mod, "Embedder", _FakeEmbedder)
    return _FakeEmbedder


@pytest.fixture
def plaintext_store(monkeypatch, tmp_path):
    """No library session: the worker falls back to tmp_path/rec_engine.db."""
    import middleware.src.constants as constants
    from middleware.src.database.unified import session as unified_session

    monkeypatch.setattr(constants, "IMAGE_TOOLKIT_DIR", tmp_path)
    monkeypatch.setattr(unified_session, "is_open", lambda: False)
    return tmp_path / "rec_engine.db"


def _worker(inputs, entries=_ENTRIES):
    from gui.src.helpers.database.recommendation_worker import RecommendationWorker

    worker = RecommendationWorker(entries=entries, all_entities=[], inputs=inputs, top_k=10)
    errors: list = []
    worker.error.connect(errors.append)
    return worker, errors


def test_execute_ranks_listings_with_cre(fake_embedder, plaintext_store):
    path_before = list(sys.path)
    worker, errors = _worker({"prompt": "space cowboys bounty", "type": "All Types"})

    results = worker._execute()

    assert errors == []
    assert sys.path == path_before
    assert plaintext_store.exists()
    assert results, "expected a non-empty ranking"
    assert all(isinstance(uid, str) and isinstance(score, float) for uid, score in results)
    assert {uid for uid, _ in results} <= _IDS
    assert results[0][0] == _ENTRIES[0]["id"]


def test_type_filter_reaches_sql(fake_embedder, plaintext_store):
    worker, errors = _worker({"prompt": "politics", "type": "Book"})

    results = worker._execute()

    assert errors == []
    assert [uid for uid, _ in results] == [_ENTRIES[2]["id"]]


def test_second_run_embeds_nothing(fake_embedder, plaintext_store):
    inputs = {"prompt": "space", "type": "All Types"}
    _worker(inputs)[0]._execute()
    _worker(inputs)[0]._execute()

    assert len(fake_embedder.batches) == 1
    assert sorted(fake_embedder.batches[0]) == sorted(_IDS)


def test_edited_listing_is_re_embedded(fake_embedder, plaintext_store):
    inputs = {"prompt": "space", "type": "All Types"}
    _worker(inputs)[0]._execute()
    edited = [dict(_ENTRIES[0], review="Rewritten review."), *_ENTRIES[1:]]
    _worker(inputs, entries=edited)[0]._execute()

    assert fake_embedder.batches[1:] == [[_ENTRIES[0]["id"]]]


def test_index_past_500_rows_is_not_re_embedded(fake_embedder, plaintext_store):
    from middleware.src.cre.core.config import Settings
    from middleware.src.cre.core.schema import MediaItem
    from middleware.src.cre.data.store import SQLiteStore

    entries = [{"id": f"id-{i:04d}", "title": f"Title {i}"} for i in range(501)]
    store = SQLiteStore(Settings(sqlite_path=str(plaintext_store)))
    store.create_collection()
    store.upsert(
        [
            EmbeddedItem(
                item=MediaItem(id=e["id"], title=e["title"]),
                dense_vector=[1.0],
                sparse_indices=[0],
                sparse_values=[1.0],
            )
            for e in entries
        ]
    )
    worker, _ = _worker({"prompt": "x"}, entries=entries)

    assert worker._collect_new_payloads(store) == []
    store.close()


def test_execute_uses_encrypted_library_store(fake_embedder, monkeypatch, tmp_path):
    backend = pytest.importorskip("backend")
    import middleware.src.constants as constants
    from middleware.src.database.unified import session as unified_session

    db = backend.database.Database(str(tmp_path / "library.db"), "pw", "salt")
    monkeypatch.setattr(constants, "IMAGE_TOOLKIT_DIR", tmp_path)
    monkeypatch.setattr(unified_session, "is_open", lambda: True)
    monkeypatch.setattr(unified_session, "get_session", lambda: db)
    try:
        worker, errors = _worker({"prompt": "space cowboys", "type": "All Types"})
        results = worker._execute()

        assert errors == []
        assert results and results[0][0] == _ENTRIES[0]["id"]
        (count,) = db.query("SELECT COUNT(*) FROM rec_engine_items", ())[0]
        assert count == len(_ENTRIES)
        assert not (tmp_path / "rec_engine.db").exists()
    finally:
        db.close()


def test_listings_embedding_worker_leaves_sys_path_alone(fake_embedder):
    from gui.src.helpers.database.listings_embedding_worker import ListingsEmbeddingWorker

    path_before = list(sys.path)
    worker = ListingsEmbeddingWorker([("m-1", "space cowboys"), ("m-2", "  ")])

    out = worker._execute()

    assert sys.path == path_before
    assert [(owner, model) for owner, model, _ in out] == [("m-1", "bge-m3")]
    assert out[0][2] == _vec("space cowboys")


def test_gui_constants_drop_the_submodule_path():
    import gui.src.constants as gui_constants
    from gui.src.constants import paths

    assert not hasattr(gui_constants, "RECOMMENDATION_ENGINE_DIR")
    assert not hasattr(paths, "RECOMMENDATION_ENGINE_DIR")
