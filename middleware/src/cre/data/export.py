"""
Phase 1 — Export the store back to a JSON file in the ingest input format.

Usage:
    recommend export --output data/backup.json [--store PATH] [--limit N] [--json]

The file round-trips: ``recommend ingest`` on it rebuilds the same items
(vectors are re-embedded, not exported).
"""

from __future__ import annotations

import json
import logging
from itertools import islice
from pathlib import Path
from typing import Any, Optional

import click

from middleware.src.cre.cli.exit_codes import ExitCode, emit_json, fail, human_console, json_option
from middleware.src.cre.core.config import get_settings
from middleware.src.cre.data.store import SQLiteStore, row_to_item

logger = logging.getLogger(__name__)


def export_items(store: Any, limit: Optional[int] = None) -> list[dict]:
    """Every row of *store* (SQLiteStore or EncryptedSQLiteStore) as ingest input.

    Keys use the input aliases (status, year, episodes, local_file, review);
    unset fields are left out and MediaItem extra keys come back top-level.
    """
    rows = islice(store.iter_metadata(), limit)
    return [row_to_item(r).model_dump(by_alias=True, exclude_none=True) for r in rows]


@click.command()
@click.option(
    "--output",
    "-o",
    "output_path",
    required=True,
    type=click.Path(),
    help="Destination JSON file.",
)
@click.option(
    "--store",
    "store_path",
    default=None,
    type=click.Path(exists=True, dir_okay=False),
    help="Plaintext store to export.  [default: SQLITE_PATH]",
)
@click.option("--limit", default=None, type=click.IntRange(min=0), help="Export at most N items.  [default: all]")
@json_option
def export(output_path: str, store_path: Optional[str], limit: Optional[int], as_json: bool) -> None:
    """Export the SQLite store to a JSON file that ingest reads back."""
    cfg = get_settings()
    if store_path:
        cfg = cfg.model_copy(update={"sqlite_path": store_path})
    out = human_console(as_json)
    dest = Path(output_path)

    out.rule("[bold cyan]Recommendation Engine — Export[/bold cyan]")

    try:
        with out.status("Fetching items from SQLite…"):
            store = SQLiteStore(cfg)
            rows = export_items(store, limit)
            store.close()
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=2, ensure_ascii=False)
    except Exception as e:
        fail(ExitCode.STORE_ERROR, f"export failed: {e}", as_json)

    if as_json:
        emit_json({"exported": len(rows), "output": str(dest)})
    else:
        out.print(f"[bold green]✓[/bold green] Exported {len(rows)} items to [green]{dest}[/green]")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    export()
