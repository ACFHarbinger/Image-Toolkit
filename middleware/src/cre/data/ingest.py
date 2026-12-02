"""
Phase 1 — Ingestion CLI entry point.

Usage:
    recommend ingest --input data/items.json [--batch-size N] [--reset] [--json]

Validates each item against the MediaItem schema, embeds in batches with
BGE-M3, and upserts to the SQLite store with a rich progress bar.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

import click
from pydantic import ValidationError
from rich.console import Console
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)

from middleware.src.cre.cli.exit_codes import ExitCode, emit_json, fail, human_console, json_option
from middleware.src.cre.core.config import Settings, get_settings
from middleware.src.cre.core.schema import MediaItem
from middleware.src.cre.data.embedder import Embedder
from middleware.src.cre.data.store import SQLiteStore

logger = logging.getLogger(__name__)
console = Console()


def load_and_validate(path: Path, out: Optional[Console] = None) -> tuple[list[MediaItem], list[dict]]:
    """Parse JSON, validate with Pydantic.  Returns (valid_items, skipped_raw)."""
    out = out or console
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, list):
        raise ValueError("input must be a JSON array of items")

    valid: list[MediaItem] = []
    skipped: list[dict] = []
    for i, item in enumerate(raw):
        try:
            valid.append(MediaItem.model_validate(item))
        except ValidationError as e:
            item_id = item.get("id", "?") if isinstance(item, dict) else "?"
            out.print(f"[yellow]⚠  Skipping item {i} (id={item_id}): {e.error_count()} validation error(s)[/yellow]")
            skipped.append(item)

    return valid, skipped


def embed_and_upsert(
    items: list[MediaItem],
    cfg: Settings,
    batch_size: Optional[int],
    out: Console,
    reset: bool = False,
) -> tuple[int, int]:
    """Embed *items* and upsert them; returns (upserted, store_total)."""
    store = SQLiteStore(cfg)
    if reset:
        conn = store._get_conn()
        conn.execute("DROP TABLE IF EXISTS items")
        conn.commit()
        out.print("[yellow]⚠  Dropped existing items table.[/yellow]")
    store.create_collection()

    embedder = Embedder(
        model_name=cfg.embed_model,
        max_length=cfg.embed_max_length,
        sparse_max_length=cfg.sparse_max_length,
    )
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=out,
    ) as progress:
        task = progress.add_task("Embedding…", total=len(items))

        def _cb(current: int, total: int) -> None:
            progress.update(task, completed=current)

        embedded = embedder.embed_batch(items, batch_size=batch_size or cfg.batch_size, progress_callback=_cb)

    with out.status(f"Upserting {len(embedded)} items to SQLite…"):
        n = store.upsert(embedded, batch_size=cfg.upsert_batch_size)
    return n, store.collection_info()["points_count"]


def validate_input(path: Path, out: Console, as_json: bool) -> tuple[list[MediaItem], list[dict]]:
    """load_and_validate with CLI exit codes: unreadable input or no valid items exit 2."""
    try:
        with out.status("Validating input…"):
            items, skipped = load_and_validate(path, out)
    except (OSError, ValueError) as e:  # JSONDecodeError is a ValueError
        fail(ExitCode.BAD_INPUT, f"cannot read {path}: {e}", as_json)
    out.print(f"[green]✓[/green] Loaded {len(items)} valid items, skipped {len(skipped)}.")
    if not items:
        fail(ExitCode.BAD_INPUT, "no valid items in the input file", as_json)
    return items, skipped


@click.command()
@click.option(
    "--input",
    "-i",
    "input_path",
    required=True,
    type=click.Path(exists=True),
    help="Path to JSON file with media items.",
)
@click.option(
    "--batch-size",
    "-b",
    default=None,
    type=click.IntRange(min=1),
    help="Embedding batch size; reduce if OOM.  [default: BATCH_SIZE]",
)
@click.option(
    "--reset",
    is_flag=True,
    default=False,
    help="Drop and recreate the items table before ingesting.",
)
@json_option
def ingest(input_path: str, batch_size: Optional[int], reset: bool, as_json: bool) -> None:
    """Ingest a JSON media library into the SQLite store."""
    cfg = get_settings()
    path = Path(input_path)
    out = human_console(as_json)

    out.rule("[bold cyan]Recommendation Engine — Ingest[/bold cyan]")
    out.print(f"Input    : [green]{path}[/green]")
    out.print(f"Storage  : [green]{cfg.sqlite_path}[/green]")

    items, skipped = validate_input(path, out, as_json)
    try:
        n, total = embed_and_upsert(items, cfg, batch_size, out, reset=reset)
    except Exception as e:
        logger.debug("ingest failed", exc_info=True)
        fail(ExitCode.STORE_ERROR, f"ingest failed: {e}", as_json)

    if as_json:
        emit_json({"ingested": n, "skipped": len(skipped), "total": total})
    else:
        out.print(f"[bold green]✓ Done.[/bold green] Upserted {n} items.  Store now has {total} total items.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    ingest()
