"""
SQLite-backed vector store — no external database required.

SQLiteStore manages a single ``items`` table in a local .db file
(default ``data/rec_engine.db``) or an in-memory database (``":memory:"``).
Dense and sparse vectors are serialised as JSON TEXT blobs; metadata fields
are stored as native SQLite types with JSON arrays for list columns.
The column and blob layout is documented in docs/modules/cre.md.

Public API mirrors the retired QdrantStore so the rest of the pipeline
requires minimal changes:
  create_collection()  — CREATE TABLE IF NOT EXISTS + migrations (idempotent)
  upsert()             — INSERT OR REPLACE batches (writes content_hash)
  delete()             — DELETE WHERE id = ?
  collection_info()    — row count + db path
  fetch_all()          — SELECT * with optional WHERE (includes vectors)
  fetch_filtered()     — SELECT metadata columns only (for scroll / history)
  iter_metadata()      — every metadata row, paged by id (export)
  content_hashes()     — id -> content_hash (embedding cache)
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from middleware.src.cre.core.config import Settings, get_settings
from middleware.src.cre.core.schema import EmbeddedItem, MediaItem

logger = logging.getLogger(__name__)

DEFAULT_EMBED_MODEL = "BAAI/bge-m3"

# Schema v0: the table as first shipped. New tables are created at v0 and
# brought up by _MIGRATIONS, so fresh and upgraded stores take one path.
_V0_COLUMNS: tuple[tuple[str, str], ...] = (
    ("id", "TEXT PRIMARY KEY"),
    ("title", "TEXT NOT NULL"),
    ("type", "TEXT"),
    ("watch_status", "TEXT"),
    ("rating", "REAL"),
    ("year_released", "INTEGER"),
    ("num_episodes_or_pages", "INTEGER"),
    ("genres", "TEXT"),  # JSON array[str]
    ("tags", "TEXT"),  # JSON array[str]
    ("associated_entities", "TEXT"),  # JSON array[str]
    ("local_file_location", "TEXT"),
    ("web_link", "TEXT"),
    ("dense_vector", "TEXT NOT NULL"),  # JSON array[float]
    ("sparse_indices", "TEXT NOT NULL"),  # JSON array[int]
    ("sparse_values", "TEXT NOT NULL"),  # JSON array[float]
)

# Additive only (W0-20): each step is ADD COLUMN, never a rename or drop.
# Index i upgrades schema version i to i + 1.
_MIGRATIONS: tuple[tuple[tuple[str, str], ...], ...] = (
    # v1: the dense-text sources and extra keys (lossless export) and the
    # embedding-cache key.
    (
        ("review_notes", "TEXT"),
        ("abstract", "TEXT"),
        ("volumes", "INTEGER"),
        ("extra", "TEXT"),  # JSON object of MediaItem extra keys
        ("content_hash", "TEXT"),
    ),
)
SCHEMA_VERSION = len(_MIGRATIONS)

_META_COLS = (
    "id",
    "title",
    "type",
    "watch_status",
    "rating",
    "year_released",
    "num_episodes_or_pages",
    "genres",
    "tags",
    "associated_entities",
    "local_file_location",
    "web_link",
    "review_notes",
    "abstract",
    "volumes",
    "extra",
)
_VECTOR_COLS = ("dense_vector", "sparse_indices", "sparse_values")
_ALL_COLS = (*_META_COLS, *_VECTOR_COLS, "content_hash")

_LIST_COLS = ("genres", "tags", "associated_entities", *_VECTOR_COLS)
# Updated in place when an item's content hash is unchanged.
_UPDATE_COLS = _META_COLS[1:]


def _create_sql(table: str) -> str:
    cols = ",\n    ".join(f"{name} {decl}" for name, decl in _V0_COLUMNS)
    return f"CREATE TABLE IF NOT EXISTS {table} (\n    {cols}\n)"


def _migration_sql(table: str, version: int, columns: set[str]) -> list[str]:
    """ALTER statements that bring *table* from *version* to SCHEMA_VERSION.

    Columns already present are skipped, so a half-applied step (crash
    between the ALTER and the version stamp) does not fail on re-run.
    """
    stmts = []
    for step in _MIGRATIONS[version:]:
        for name, decl in step:
            if name not in columns:
                stmts.append(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    return stmts


def content_hash(item: MediaItem, embed_model: str) -> str:
    """Embedding-cache key: sha256 over the model and both embedded texts."""
    h = hashlib.sha256()
    for part in (embed_model, item.dense_text, item.sparse_text):
        h.update(part.encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()


def _item_values(item: MediaItem) -> tuple:
    """Metadata column values for *item*, in _META_COLS order."""
    extra = item.model_extra or {}
    return (
        item.id,
        item.title,
        item.type or "",
        item.watch_status or "",
        item.rating,
        item.year_released,
        item.num_episodes_or_pages,
        json.dumps(item.genres),
        json.dumps(item.tags),
        json.dumps(item.associated_entities),
        item.local_file_location or "",
        item.web_link or "",
        item.review_notes,
        item.abstract,
        item.volumes,
        json.dumps(extra, ensure_ascii=False) if extra else None,
    )


def _row_values(ei: EmbeddedItem, embed_model: str) -> tuple:
    return (
        *_item_values(ei.item),
        json.dumps(ei.dense_vector),
        json.dumps(ei.sparse_indices),
        json.dumps(ei.sparse_values),
        content_hash(ei.item, embed_model),
    )


def _decode(d: dict) -> dict:
    for col in _LIST_COLS:
        if col in d:
            raw = d[col]
            d[col] = json.loads(raw) if raw else []
    if "extra" in d:
        d["extra"] = json.loads(d["extra"]) if d["extra"] else {}
    return d


def row_to_item(row: dict) -> MediaItem:
    """Rebuild the MediaItem a stored row came from (inverse of upsert).

    Upsert writes ``""`` for missing type / status / file / link, so ``""``
    maps back to None. Numbers keep 0.
    """
    extra = row.get("extra") or {}
    return MediaItem.model_validate(
        {
            **extra,
            "id": row["id"],
            "title": row["title"],
            "type": row.get("type") or None,
            "status": row.get("watch_status") or None,
            "rating": row.get("rating"),
            "year": row.get("year_released"),
            "episodes": row.get("num_episodes_or_pages"),
            "genres": row.get("genres") or [],
            "tags": row.get("tags") or [],
            "associated_entities": row.get("associated_entities") or [],
            "local_file": row.get("local_file_location") or None,
            "web_link": row.get("web_link") or None,
            "review": row.get("review_notes"),
            "abstract": row.get("abstract"),
            "volumes": row.get("volumes"),
        }
    )


class _StoreBase:
    """Shared embedding-cache helpers; subclasses provide the SQL plumbing."""

    embed_model: str

    def content_hashes(self) -> dict[str, Optional[str]]:
        raise NotImplementedError

    def split_by_hash(self, items: list[MediaItem]) -> tuple[list[MediaItem], list[MediaItem]]:
        """Split *items* into (stale, unchanged) against the stored hashes.

        Stale items are new, edited, embedded under another model, or stored
        before content_hash existed (NULL); only those need embedding.
        """
        stored = self.content_hashes()
        stale: list[MediaItem] = []
        unchanged: list[MediaItem] = []
        for item in items:
            h = stored.get(item.id)
            if h is not None and h == content_hash(item, self.embed_model):
                unchanged.append(item)
            else:
                stale.append(item)
        return stale, unchanged

    def iter_metadata(self, page_size: int = 500) -> Iterator[dict]:
        """Yield every metadata row ordered by id, one page at a time."""
        last = None
        while True:
            where, params = ("id > ?", [last]) if last is not None else ("", [])
            page = self._select_meta(where, params, page_size, order_by_id=True)
            yield from page
            if len(page) < page_size:
                return
            last = page[-1]["id"]

    def _select_meta(self, where_clause: str, params: list, limit: int, order_by_id: bool = False) -> list[dict]:
        raise NotImplementedError

    def fetch_filtered(
        self,
        where_clause: str = "",
        params: Optional[list] = None,
        limit: int = 500,
    ) -> list[dict]:
        """
        Fetch metadata rows (without vectors) for scroll and history profile.

        JSON columns are decoded back to Python values before returning.
        ``limit=-1`` means no limit.
        """
        return self._select_meta(where_clause, list(params or []), limit)


def _meta_sql(table: str, where_clause: str, limit: int, order_by_id: bool) -> str:
    sql = f"SELECT {', '.join(_META_COLS)} FROM {table}"
    if where_clause:
        sql += f" WHERE {where_clause}"
    if order_by_id:
        sql += " ORDER BY id"
    return sql + f" LIMIT {int(limit)}"


def _apply_migrations(
    table: str,
    version: int,
    columns: set[str],
    execute: Callable[[str], Any],
) -> bool:
    """Run pending migrations; returns True when the version stamp must move."""
    if version > SCHEMA_VERSION:
        logger.warning(
            "%s is at schema v%d, newer than this build (v%d); leaving it as is.",
            table,
            version,
            SCHEMA_VERSION,
        )
        return False
    for stmt in _migration_sql(table, version, columns):
        execute(stmt)
    if version < SCHEMA_VERSION:
        logger.info("Migrated %s from schema v%d to v%d", table, version, SCHEMA_VERSION)
        return True
    return False


class SQLiteStore(_StoreBase):
    """
    Manages the SQLite items table for the recommendation engine.

    The schema version lives in ``PRAGMA user_version``; ``items`` is the
    only table in this file.

    Usage
    -----
    store = SQLiteStore()
    store.create_collection()          # idempotent
    store.upsert(embedded_items)
    info = store.collection_info()
    """

    def __init__(self, settings: Optional[Settings] = None):
        self._cfg = settings or get_settings()
        self.embed_model = self._cfg.embed_model
        self._conn: Optional[sqlite3.Connection] = None

    # ------------------------------------------------------------------
    # Connection
    # ------------------------------------------------------------------

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            db_path = self._cfg.sqlite_path
            if db_path != ":memory:":
                Path(db_path).parent.mkdir(parents=True, exist_ok=True)
                self._conn = sqlite3.connect(db_path, check_same_thread=False)
                self._conn.execute("PRAGMA journal_mode=WAL")
            else:
                self._conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            logger.info("Connected to SQLite at %s", db_path)
            # Read-only commands (query, info, export) never call
            # create_collection, so an old table is upgraded on connect.
            if self._table_exists():
                self._migrate(existed=True)
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _table_exists(self) -> bool:
        assert self._conn is not None
        cur = self._conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='items'")
        return cur.fetchone() is not None

    def _migrate(self, existed: bool) -> None:
        conn = self._conn
        assert conn is not None
        # A dropped-and-recreated table (ingest --reset) is v0 whatever the
        # file-wide user_version says.
        version = conn.execute("PRAGMA user_version").fetchone()[0] if existed else 0
        columns = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
        if _apply_migrations("items", version, columns, conn.execute):
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.commit()

    def schema_version(self) -> int:
        return self._get_conn().execute("PRAGMA user_version").fetchone()[0]

    # ------------------------------------------------------------------
    # Collection management
    # ------------------------------------------------------------------

    def create_collection(self) -> bool:
        """
        Create the items table if it does not exist and apply pending
        migrations.  Idempotent.

        Returns True when the table was created, False when it already existed.
        """
        conn = self._get_conn()
        existed = self._table_exists()
        conn.execute(_create_sql("items"))
        self._migrate(existed)
        if not existed:
            logger.info("Created 'items' table at %s", self._cfg.sqlite_path)
        return not existed

    def collection_info(self) -> dict:
        """Return row count and database path."""
        conn = self._get_conn()
        (count,) = conn.execute("SELECT COUNT(*) FROM items").fetchone()
        return {
            "points_count": count,
            "collection": "items",
            "storage": self._cfg.sqlite_path,
        }

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def upsert(self, items: list[EmbeddedItem], batch_size: int = 64) -> int:
        """
        Upsert a list of EmbeddedItems to SQLite.

        Returns the number of rows inserted or replaced.
        """
        conn = self._get_conn()
        sql = f"INSERT OR REPLACE INTO items ({', '.join(_ALL_COLS)}) VALUES ({', '.join('?' * len(_ALL_COLS))})"
        upserted = 0
        for start in range(0, len(items), batch_size):
            rows = [_row_values(ei, self.embed_model) for ei in items[start : start + batch_size]]
            conn.executemany(sql, rows)
            conn.commit()
            upserted += len(rows)
            logger.debug("Upserted %d/%d rows", upserted, len(items))
        return upserted

    def update_metadata(self, items: list[MediaItem]) -> int:
        """Rewrite metadata of existing rows, keeping their vectors and hash."""
        if not items:
            return 0
        conn = self._get_conn()
        sql = f"UPDATE items SET {', '.join(f'{c} = ?' for c in _UPDATE_COLS)} WHERE id = ?"
        conn.executemany(sql, [(*_item_values(it)[1:], it.id) for it in items])
        conn.commit()
        return len(items)

    def delete(self, item_id: str) -> int:
        """Delete *item_id*; returns the number of rows removed (0 or 1)."""
        conn = self._get_conn()
        cur = conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
        conn.commit()
        return cur.rowcount

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def fetch_all(
        self,
        where_clause: str = "",
        params: Optional[list] = None,
    ) -> list[dict]:
        """
        Fetch all rows (including vectors) matching the optional WHERE clause.

        JSON columns are decoded back to Python values before returning.
        """
        conn = self._get_conn()
        sql = "SELECT * FROM items"
        if where_clause:
            sql += f" WHERE {where_clause}"
        cur = conn.execute(sql, params or [])
        return [_decode(dict(row)) for row in cur.fetchall()]

    def _select_meta(self, where_clause: str, params: list, limit: int, order_by_id: bool = False) -> list[dict]:
        conn = self._get_conn()
        cur = conn.execute(_meta_sql("items", where_clause, limit, order_by_id), params)
        return [_decode(dict(row)) for row in cur.fetchall()]

    def content_hashes(self) -> dict[str, Optional[str]]:
        return {r[0]: r[1] for r in self._get_conn().execute("SELECT id, content_hash FROM items")}


class EncryptedSQLiteStore(_StoreBase):
    """
    Drop-in replacement for :class:`SQLiteStore`, backed by an already-open
    ``base.database.Database`` handle (Image Toolkit's unified, encrypted
    SQLCipher store) instead of a plaintext ``sqlite3`` file.

    Storage-layer swap only -- the SQL text and the calling code's
    retrieval/scoring logic (HybridRetriever, Scorer, RRF fusion) are
    completely unaware of the difference; only ``upsert``/``fetch_*``'s
    row-decoding needed adapting, since ``Database.query()`` returns plain
    tuples (positional) rather than ``sqlite3.Row`` (name-addressable).

    Unlike ``SQLiteStore``, this class does not own its connection -- the
    caller opens (and eventually closes) the ``Database`` handle, matching
    DB.2's session-keyed-handle design. This also means this class never
    needs vault credentials itself: whoever already has an open handle
    (e.g. Image Toolkit's unified library session, opened once at login)
    just passes it in.

    ``PRAGMA user_version`` belongs to the unified schema, so the version of
    this table is a row in ``cre_schema_version``.
    """

    VERSION_TABLE = "cre_schema_version"

    def __init__(self, db, table_name: str = "rec_engine_items", embed_model: str = DEFAULT_EMBED_MODEL):
        self._db = db
        self._table = table_name
        self.embed_model = embed_model
        self._migrated = False

    # ------------------------------------------------------------------
    # Connection (no-ops -- the caller owns the handle's lifecycle)
    # ------------------------------------------------------------------

    def close(self) -> None:
        pass

    # ------------------------------------------------------------------
    # Collection management
    # ------------------------------------------------------------------

    def _table_exists(self) -> bool:
        rows = self._db.query(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (self._table,),
        )
        return len(rows) > 0

    def _ensure_version_table(self) -> None:
        self._db.execute(
            f"CREATE TABLE IF NOT EXISTS {self.VERSION_TABLE} (table_name TEXT PRIMARY KEY, version INTEGER NOT NULL)",
            (),
        )

    def schema_version(self) -> int:
        self._ensure_version_table()
        rows = self._db.query(f"SELECT version FROM {self.VERSION_TABLE} WHERE table_name = ?", (self._table,))
        return int(rows[0][0]) if rows else 0

    def _migrate(self, existed: bool) -> None:
        self._ensure_version_table()
        version = self.schema_version() if existed else 0
        columns = {r[1] for r in self._db.query(f"PRAGMA table_info({self._table})", ())}
        if _apply_migrations(self._table, version, columns, lambda s: self._db.execute(s, ())):
            self._db.execute(
                f"INSERT OR REPLACE INTO {self.VERSION_TABLE} (table_name, version) VALUES (?, ?)",
                (self._table, SCHEMA_VERSION),
            )
        self._migrated = True

    def _ensure_migrated(self) -> None:
        if not self._migrated and self._table_exists():
            self._migrate(existed=True)

    def create_collection(self) -> bool:
        existed = self._table_exists()
        self._db.execute(_create_sql(self._table), ())
        self._migrate(existed)
        if not existed:
            logger.info("Created '%s' table in the unified library store", self._table)
        return not existed

    def collection_info(self) -> dict:
        (count,) = self._db.query(f"SELECT COUNT(*) FROM {self._table}", ())[0]
        return {
            "points_count": count,
            "collection": self._table,
            "storage": "library.db (encrypted, unified store)",
        }

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def upsert(self, items: list[EmbeddedItem], batch_size: int = 64) -> int:
        self._ensure_migrated()
        upserted = 0
        placeholders = ", ".join("?" * len(_ALL_COLS))
        sql = f"INSERT OR REPLACE INTO {self._table} ({', '.join(_ALL_COLS)}) VALUES ({placeholders})"

        for start in range(0, len(items), batch_size):
            rows = [_row_values(ei, self.embed_model) for ei in items[start : start + batch_size]]
            if rows:
                self._db.executemany(sql, rows)
            upserted += len(rows)
            logger.debug("Upserted %d/%d rows", upserted, len(items))

        return upserted

    def update_metadata(self, items: list[MediaItem]) -> int:
        """Rewrite metadata of existing rows, keeping their vectors and hash."""
        if not items:
            return 0
        self._ensure_migrated()
        sql = f"UPDATE {self._table} SET {', '.join(f'{c} = ?' for c in _UPDATE_COLS)} WHERE id = ?"
        self._db.executemany(sql, [(*_item_values(it)[1:], it.id) for it in items])
        return len(items)

    def delete(self, item_id: str) -> int:
        """Delete *item_id*; returns the number of rows removed (0 or 1)."""
        # Database.execute returns the affected row count.
        return int(self._db.execute(f"DELETE FROM {self._table} WHERE id = ?", (item_id,)) or 0)

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def fetch_all(
        self,
        where_clause: str = "",
        params: Optional[list] = None,
    ) -> list[dict]:
        self._ensure_migrated()
        sql = f"SELECT {', '.join(_ALL_COLS)} FROM {self._table}"
        if where_clause:
            sql += f" WHERE {where_clause}"
        rows = self._db.query(sql, tuple(params or []))
        return [_decode(dict(zip(_ALL_COLS, row, strict=False))) for row in rows]

    def _select_meta(self, where_clause: str, params: list, limit: int, order_by_id: bool = False) -> list[dict]:
        self._ensure_migrated()
        rows = self._db.query(_meta_sql(self._table, where_clause, limit, order_by_id), tuple(params))
        return [_decode(dict(zip(_META_COLS, row, strict=False))) for row in rows]

    def content_hashes(self) -> dict[str, Optional[str]]:
        self._ensure_migrated()
        return {r[0]: r[1] for r in self._db.query(f"SELECT id, content_hash FROM {self._table}", ())}
