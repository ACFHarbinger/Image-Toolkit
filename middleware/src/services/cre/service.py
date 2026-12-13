"""Content Recommendation Engine (CRE) service implementation.

Canonical service home for CRE hybrid retrieval, ranking, and recommendations
(W0-03 Phase C, #867).
"""

from __future__ import annotations

import os
import time
from typing import Any

from middleware.src.services.base import CommandValidationError
from middleware.src.services.cre.commands import (
    IndexMediaItemCommand,
    IndexMediaItemResult,
    RecommendationItem,
    RecommendCommand,
    RecommendResult,
)
from middleware.src.services.cre.protocols import CreServiceProtocol


def _default_settings() -> Any:
    """CRE settings; the store is the Qt worker's rec_engine.db unless SQLITE_PATH is set.

    CRE's own default (``data/rec_engine.db``) is relative to the working
    directory, so it would land wherever the process was started.
    """
    from middleware.src.cre.core.config import Settings

    if os.environ.get("SQLITE_PATH"):
        return Settings()
    from middleware.src.constants import IMAGE_TOOLKIT_DIR

    return Settings(sqlite_path=str(IMAGE_TOOLKIT_DIR / "rec_engine.db"))


class CreService(CreServiceProtocol):
    """Canonical domain service for content recommendation and hybrid search.

    Indexing and recommendation share one ``Settings``, so items indexed here
    are the ones the recommendation pipeline retrieves.
    """

    def __init__(
        self,
        pipeline: Any = None,
        store: Any = None,
        embedder: Any = None,
        settings: Any = None,
    ) -> None:
        """Initialize CreService with optional pipeline, store, embedder or settings."""
        self._pipeline = pipeline
        self._pipelines: dict[tuple[int, bool, bool], Any] = {}
        self._store = store
        self._embedder = embedder
        self._settings = settings

    def _get_settings(self) -> Any:
        if self._settings is None:
            self._settings = _default_settings()
        return self._settings

    def _get_pipeline(self, command: RecommendCommand) -> Any:
        if self._pipeline is not None:
            return self._pipeline
        key = (command.top_k, command.use_reranker, command.explain)
        if key not in self._pipelines:
            from middleware.src.cre.search.pipeline import RecommendationPipeline

            self._pipelines[key] = RecommendationPipeline(
                top_k=command.top_k,
                use_reranker=command.use_reranker,
                explain=command.explain,
                settings=self._get_settings(),
            )
        return self._pipelines[key]

    def _get_store(self) -> Any:
        if self._store is None:
            from middleware.src.cre.data.store import SQLiteStore

            store = SQLiteStore(self._get_settings())
            store.create_collection()
            self._store = store
        return self._store

    def _get_embedder(self) -> Any:
        if self._embedder is None:
            from middleware.src.cre.data.embedder import Embedder

            self._embedder = Embedder(self._get_settings().embed_model)
        return self._embedder

    def recommend(self, command: RecommendCommand) -> RecommendResult:
        """Execute recommendation query using hybrid retrieval and scoring.

        CRE keeps no per-user model, so ``user_id`` does not change results.
        """
        t0 = time.monotonic()
        if not command.query.strip():
            raise CommandValidationError("Query string must not be empty", field="query")

        try:
            pipeline = self._get_pipeline(command)
        except Exception as exc:
            return RecommendResult(
                success=False,
                elapsed_seconds=round(time.monotonic() - t0, 4),
                error=f"recommendation pipeline unavailable: {exc}",
            )

        try:
            items: list[RecommendationItem] = []
            for res in pipeline.run(command.query):
                item = res.item
                media_type = str(item.type or "other")
                if command.media_types and media_type not in command.media_types:
                    continue
                reasons = [str(r) for r in (res.reasons or [])]
                items.append(
                    RecommendationItem(
                        item_id=item.id,
                        title=item.title,
                        media_type=media_type,
                        score=float(res.recommendation_value),
                        explanation="; ".join(reasons) or None,
                    )
                )
            items = items[: command.top_k]
            return RecommendResult(
                success=True,
                items=tuple(items),
                total_found=len(items),
                elapsed_seconds=round(time.monotonic() - t0, 4),
            )
        except Exception as exc:
            return RecommendResult(
                success=False,
                elapsed_seconds=round(time.monotonic() - t0, 4),
                error=str(exc),
            )

    def index_item(self, command: IndexMediaItemCommand) -> IndexMediaItemResult:
        """Embed a media item and upsert it into the CRE store."""
        if not command.item_id.strip():
            raise CommandValidationError("item_id must not be empty", field="item_id")
        if not command.title.strip():
            raise CommandValidationError("title must not be empty", field="title")

        def failure(error: str) -> IndexMediaItemResult:
            return IndexMediaItemResult(success=False, item_id=command.item_id, error=error)

        try:
            store = self._get_store()
        except Exception as exc:
            return failure(f"recommendation store unavailable: {exc}")
        if not callable(getattr(store, "upsert", None)) or not callable(getattr(store, "fetch_all", None)):
            return failure("recommendation store has no upsert/fetch_all")

        try:
            from middleware.src.cre.core.schema import EmbeddedItem, MediaItem

            item = MediaItem(
                id=command.item_id,
                title=command.title,
                type=command.media_type,
                tags=list(command.tags),
                review_notes=command.description or None,
            )
            embedder = self._get_embedder()
            dense = embedder.embed_dense(item.dense_text)
            sparse_indices, sparse_values = embedder.embed_sparse(item.sparse_text)
            count = store.upsert(
                [
                    EmbeddedItem(
                        item=item,
                        dense_vector=dense,
                        sparse_indices=sparse_indices,
                        sparse_values=sparse_values,
                    )
                ]
            )
            if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
                return failure("upsert did not persist the item")
            rows = store.fetch_all("id = ?", [command.item_id])
            if not any(row.get("id") == command.item_id for row in rows or []):
                return failure("indexed item was not returned by the store")
            return IndexMediaItemResult(success=True, item_id=command.item_id)
        except Exception as exc:
            return failure(str(exc))
