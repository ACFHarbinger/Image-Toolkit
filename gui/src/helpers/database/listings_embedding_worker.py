"""Background worker for DB.7's listings semantic-embedding backfill
(media_items/entities), mirroring ``embedding_worker.py``'s
``ImageEmbeddingWorker`` exactly -- ``QThread`` subclass overriding
``run()``, not ``QObject`` + ``moveToThread`` (JPype-JVM-safe pattern).

Reuses the CRE's BGE-M3 ``Embedder`` (``middleware/src/cre/data/embedder.py``)
instead of loading a second copy of the model or inventing a new embedding
pathway -- same principle DB.7's image side used
(reusing the Similarity tab's existing open_clip embedder).
"""

from typing import List, Tuple

from PySide6.QtCore import Signal

from gui.src.helpers.base import BaseQThreadWorker


class ListingsEmbeddingWorker(BaseQThreadWorker):
    """*owner_type*: "media_item" or "entity" -- selects which text-building
    function is used; *items*: [(id, text), ...], already composed by the
    caller (e.g. "{title}. {type}. {genres}. {review}" for a media item)."""

    finished = Signal(list)  # [(owner_id, model, vector), ...], ready for one transaction

    MODEL = "bge-m3"

    def __init__(self, items: List[Tuple[str, str]]):
        super().__init__()
        self.items = items

    def _execute(self) -> object:
        try:
            from middleware.src.cre.data.embedder import Embedder
        except ImportError as exc:
            self.error.emit(f"BGE-M3 embedder unavailable: {exc}")
            return None

        embedder = Embedder()
        total = len(self.items)
        results: List[Tuple[str, str, object]] = []
        for i, (owner_id, text) in enumerate(self.items):
            if self._cancelled:
                return None
            if text and text.strip():
                vector = embedder.embed_dense(text)
                results.append((owner_id, self.MODEL, vector))
            self.progress.emit(i + 1, total)

        return results
