"""
Tests for src/store.py — SQLiteStore collection management and upsert.

All tests use real in-memory SQLite via the cfg fixture (tmp_path per test).
"""

from __future__ import annotations

from middleware.src.cre.data.store import SQLiteStore


class TestCreateCollection:
    def test_creates_new_table(self, cfg):
        store = SQLiteStore(cfg)
        created = store.create_collection()
        assert created is True

    def test_idempotent_on_existing_table(self, cfg):
        store = SQLiteStore(cfg)
        store.create_collection()
        created = store.create_collection()
        assert created is False

    def test_collection_info_after_creation(self, cfg):
        store = SQLiteStore(cfg)
        store.create_collection()
        info = store.collection_info()
        assert info["points_count"] == 0
        assert info["storage"] == cfg.sqlite_path

    def test_collection_is_queryable_after_creation(self, cfg):
        store = SQLiteStore(cfg)
        store.create_collection()
        rows = store.fetch_all()
        assert rows == []


class TestUpsert:
    def test_upsert_stores_items(self, cfg, sample_items, mock_embedder):
        store = SQLiteStore(cfg)
        store.create_collection()
        embedded = mock_embedder.embed_batch(sample_items)
        n = store.upsert(embedded)
        assert n == 3

    def test_upsert_reflected_in_count(self, cfg, sample_items, mock_embedder):
        store = SQLiteStore(cfg)
        store.create_collection()
        embedded = mock_embedder.embed_batch(sample_items)
        store.upsert(embedded)
        info = store.collection_info()
        assert info["points_count"] == 3

    def test_upsert_payload_contains_required_fields(self, cfg, sample_items, mock_embedder):
        store = SQLiteStore(cfg)
        store.create_collection()
        embedded = mock_embedder.embed_batch(sample_items[:1])
        store.upsert(embedded)
        rows = store.fetch_all()
        assert len(rows) == 1
        row = rows[0]
        assert "id" in row
        assert "title" in row
        assert "type" in row
        assert "watch_status" in row
        assert "rating" in row
        assert "year_released" in row
        assert "genres" in row
        assert "tags" in row

    def test_upsert_empty_list_returns_zero(self, cfg):
        store = SQLiteStore(cfg)
        store.create_collection()
        assert store.upsert([]) == 0

    def test_upsert_respects_batch_size(self, cfg, sample_items, mock_embedder):
        store = SQLiteStore(cfg)
        store.create_collection()
        embedded = mock_embedder.embed_batch(sample_items)
        n = store.upsert(embedded, batch_size=2)
        # All items should still be stored regardless of batch size
        assert n == 3
        assert store.collection_info()["points_count"] == 3

    def test_upsert_is_idempotent(self, cfg, sample_items, mock_embedder):
        store = SQLiteStore(cfg)
        store.create_collection()
        embedded = mock_embedder.embed_batch(sample_items[:1])
        store.upsert(embedded)
        store.upsert(embedded)  # same item twice
        assert store.collection_info()["points_count"] == 1


class TestCollectionInfo:
    def test_returns_zero_for_empty_collection(self, cfg):
        store = SQLiteStore(cfg)
        store.create_collection()
        info = store.collection_info()
        assert info["points_count"] == 0

    def test_returns_count_after_upsert(self, cfg, sample_items, mock_embedder):
        store = SQLiteStore(cfg)
        store.create_collection()
        embedded = mock_embedder.embed_batch(sample_items)
        store.upsert(embedded)
        info = store.collection_info()
        assert info["points_count"] == 3


class TestDelete:
    def test_delete_removes_item(self, cfg, sample_items, mock_embedder):
        store = SQLiteStore(cfg)
        store.create_collection()
        embedded = mock_embedder.embed_batch(sample_items[:1])
        store.upsert(embedded)
        item_id = sample_items[0].id
        assert store.delete(item_id) == 1
        assert store.collection_info()["points_count"] == 0

    def test_delete_nonexistent_is_silent(self, cfg):
        store = SQLiteStore(cfg)
        store.create_collection()
        assert store.delete("nonexistent-id") == 0  # should not raise

    def test_encrypted_delete_returns_row_count(self):
        from middleware.src.cre.data.store import EncryptedSQLiteStore

        class _Db:
            def execute(self, sql, params=()):
                return 1 if params == ("x",) else 0

        store = EncryptedSQLiteStore(_Db())
        assert (store.delete("x"), store.delete("y")) == (1, 0)


# The table as first shipped (schema v0), spelled out so a later edit to
# store.py cannot silently change what "old" means here.
_V0_DDL = """
CREATE TABLE items (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, type TEXT, watch_status TEXT,
    rating REAL, year_released INTEGER, num_episodes_or_pages INTEGER,
    genres TEXT, tags TEXT, associated_entities TEXT,
    local_file_location TEXT, web_link TEXT,
    dense_vector TEXT NOT NULL, sparse_indices TEXT NOT NULL, sparse_values TEXT NOT NULL
)
"""
_V0_ROW = (
    "old-1",
    "Old Title",
    "movie",
    "watched",
    8.0,
    1999,
    1,
    '["Drama"]',
    "[]",
    "[]",
    "",
    "",
    "[1.0]",
    "[1]",
    "[0.5]",
)
_NEW_COLS = {"review_notes", "abstract", "volumes", "extra", "content_hash"}


def _make_v0_db(path: str) -> None:
    import sqlite3

    conn = sqlite3.connect(path)
    conn.execute(_V0_DDL)
    conn.execute(f"INSERT INTO items VALUES ({', '.join('?' * len(_V0_ROW))})", _V0_ROW)
    conn.commit()
    conn.close()


def _columns(store: SQLiteStore) -> set[str]:
    return {r[1] for r in store._get_conn().execute("PRAGMA table_info(items)")}


class TestMigrations:
    def test_v0_table_gains_columns_and_keeps_rows(self, cfg):
        from middleware.src.cre.data.store import SCHEMA_VERSION

        _make_v0_db(cfg.sqlite_path)
        store = SQLiteStore(cfg)
        assert store.create_collection() is False
        assert _columns(store) >= _NEW_COLS
        assert store.schema_version() == SCHEMA_VERSION
        (row,) = store.fetch_all()
        assert (row["id"], row["title"], row["genres"], row["dense_vector"]) == ("old-1", "Old Title", ["Drama"], [1.0])
        assert row["content_hash"] is None and row["extra"] == {}

    def test_read_path_upgrades_without_create_collection(self, cfg):
        _make_v0_db(cfg.sqlite_path)
        rows = SQLiteStore(cfg).fetch_filtered()
        assert rows[0]["review_notes"] is None

    def test_fresh_table_is_stamped(self, cfg):
        from middleware.src.cre.data.store import SCHEMA_VERSION

        store = SQLiteStore(cfg)
        store.create_collection()
        assert store.schema_version() == SCHEMA_VERSION
        assert _columns(store) >= _NEW_COLS

    def test_dropped_table_is_rebuilt_despite_stamp(self, cfg):
        store = SQLiteStore(cfg)
        store.create_collection()
        conn = store._get_conn()
        conn.execute("DROP TABLE items")
        conn.commit()
        store.create_collection()
        assert _columns(store) >= _NEW_COLS

    def test_half_applied_migration_reruns(self, cfg):
        _make_v0_db(cfg.sqlite_path)
        import sqlite3

        conn = sqlite3.connect(cfg.sqlite_path)
        conn.execute("ALTER TABLE items ADD COLUMN review_notes TEXT")
        conn.commit()
        conn.close()
        store = SQLiteStore(cfg)
        store.create_collection()
        assert _columns(store) >= _NEW_COLS

    def test_upsert_persists_dense_sources_and_extra(self, cfg, mock_embedder):
        from middleware.src.cre.core.schema import MediaItem

        item = MediaItem.model_validate(
            {"id": "p1", "title": "Paper", "abstract": "About things.", "volumes": 3, "review": "Good.", "source": "x"}
        )
        store = SQLiteStore(cfg)
        store.create_collection()
        store.upsert(mock_embedder.embed_batch([item]))
        (row,) = store.fetch_filtered()
        assert (row["abstract"], row["volumes"], row["review_notes"], row["extra"]) == (
            "About things.",
            3,
            "Good.",
            {"source": "x"},
        )


class TestContentHash:
    def test_hash_depends_on_model_and_texts(self, sample_items):
        from middleware.src.cre.data.store import content_hash

        a = sample_items[0]
        assert content_hash(a, "m1") == content_hash(a.model_copy(), "m1")
        assert content_hash(a, "m1") != content_hash(a, "m2")
        assert content_hash(a, "m1") != content_hash(a.model_copy(update={"review_notes": "edited"}), "m1")
        # rating is metadata, not embedded text
        assert content_hash(a, "m1") == content_hash(a.model_copy(update={"rating": 1.0}), "m1")

    def test_split_by_hash(self, cfg, sample_items, mock_embedder):
        store = SQLiteStore(cfg)
        store.create_collection()
        store.upsert(mock_embedder.embed_batch(sample_items[:2]))
        edited = sample_items[1].model_copy(update={"tags": ["new-tag"]})
        stale, unchanged = store.split_by_hash([sample_items[0], edited, sample_items[2]])
        assert [i.id for i in unchanged] == [sample_items[0].id]
        assert [i.id for i in stale] == [sample_items[1].id, sample_items[2].id]

    def test_null_hash_and_other_model_are_stale(self, cfg, sample_items, mock_embedder):
        store = SQLiteStore(cfg)
        store.create_collection()
        store.upsert(mock_embedder.embed_batch(sample_items[:1]))
        store.embed_model = "other/model"
        assert store.split_by_hash(sample_items[:1])[0] == sample_items[:1]
        store._get_conn().execute("UPDATE items SET content_hash = NULL")
        store.embed_model = cfg.embed_model
        assert store.split_by_hash(sample_items[:1])[0] == sample_items[:1]

    def test_update_metadata_keeps_vectors(self, cfg, sample_items, mock_embedder):
        store = SQLiteStore(cfg)
        store.create_collection()
        store.upsert(mock_embedder.embed_batch(sample_items[:1]))
        before = store.fetch_all()[0]
        store.update_metadata([sample_items[0].model_copy(update={"rating": 2.0, "watch_status": "dropped"})])
        after = store.fetch_all()[0]
        assert (after["rating"], after["watch_status"]) == (2.0, "dropped")
        assert after["dense_vector"] == before["dense_vector"]
        assert after["content_hash"] == before["content_hash"]


class TestIterMetadata:
    def test_pages_cover_every_row_once(self, cfg, mock_embedder):
        from middleware.src.cre.core.schema import MediaItem

        items = [MediaItem(id=f"id-{i:03d}", title=f"T{i}") for i in range(7)]
        store = SQLiteStore(cfg)
        store.create_collection()
        store.upsert(mock_embedder.embed_batch(items))
        ids = [r["id"] for r in store.iter_metadata(page_size=3)]
        assert ids == sorted(i.id for i in items)
