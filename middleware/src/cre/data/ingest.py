"""
Phase 1 — Ingestion CLI entry point.

Usage:
    recommend ingest --input data/items.json [--batch-size N] [--reset] [--json]

Validates each item against the MediaItem schema, embeds in batches with
BGE-M3, and upserts to the SQLite store with a rich progress bar. Items whose
content hash (model + embedded texts) matches the stored row keep their
vectors and only get their metadata rewritten.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import click
from pydantic import ValidationError
from rich.console import Console
from rich.markup import escape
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


_PREVIEW_CHARS = 60


def describe_validation_error(index: int, raw: object, err: ValidationError) -> list[str]:
    """One header line for a skipped record, then one line per failing field."""
    item_id = raw.get("id", "?") if isinstance(raw, dict) else "?"
    lines = [f"Skipping item {index} (id={item_id}): {err.error_count()} validation error(s)"]
    for e in err.errors():
        loc = ".".join(str(p) for p in e["loc"]) or "<record>"
        preview = repr(e.get("input"))
        if len(preview) > _PREVIEW_CHARS:
            preview = preview[: _PREVIEW_CHARS - 1] + "…"
        lines.append(f"    {loc}: {e['msg']} (got {preview})")
    return lines


def load_and_validate(path: Path, out: Optional[Console] = None) -> tuple[list[MediaItem], list[dict]]:
    """Parse JSON, validate with Pydantic.  Returns (valid_items, skipped_raw).

    Records are keyed by ``id`` (the dedup key); when one id appears twice the
    last record wins and a warning names both indexes.

    Raises ValueError for malformed JSON (with line and column) or a top
    level that is not an array, OSError when the file cannot be read.
    """
    out = out or console
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError(f"invalid JSON at line {e.lineno}, column {e.colno}: {e.msg}") from None
    if not isinstance(raw, list):
        raise ValueError(f"input must be a JSON array of items, got {type(raw).__name__}")

    by_id: dict[str, tuple[int, MediaItem]] = {}
    skipped: list[dict] = []
    for i, item in enumerate(raw):
        try:
            valid = MediaItem.model_validate(item)
        except ValidationError as e:
            lines = describe_validation_error(i, item, e)
            out.print(f"[yellow]⚠  {escape(lines[0])}[/yellow]")
            for line in lines[1:]:
                out.print(escape(line), soft_wrap=True)
            skipped.append(item)
            continue
        if valid.id in by_id:
            first = by_id.pop(valid.id)[0]
            out.print(
                f"[yellow]⚠  Duplicate id {escape(valid.id)} at items {first} and {i}; keeping item {i}[/yellow]",
                soft_wrap=True,
            )
        by_id[valid.id] = (i, valid)

    return [v for _, v in by_id.values()], skipped


@dataclass
class UpsertSummary:
    upserted: int  # rows written: embedded plus metadata-only refreshes
    embedded: int
    unchanged: int  # content hash matched; vectors kept, metadata rewritten
    total: int  # rows in the store afterwards


def embed_and_upsert(
    items: list[MediaItem],
    cfg: Settings,
    batch_size: Optional[int],
    out: Console,
    reset: bool = False,
) -> UpsertSummary:
    """Embed the items whose content hash changed, refresh the rest in place."""
    store = SQLiteStore(cfg)
    if reset:
        conn = store._get_conn()
        conn.execute("DROP TABLE IF EXISTS items")
        conn.commit()
        out.print("[yellow]⚠  Dropped existing items table.[/yellow]")
    store.create_collection()

    stale, unchanged = store.split_by_hash(items)
    if unchanged:
        out.print(f"[dim]{len(unchanged)} item(s) unchanged since the last ingest; keeping their vectors.[/dim]")
        store.update_metadata(unchanged)

    embedded = []
    if stale:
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
            task = progress.add_task("Embedding…", total=len(stale))

            def _cb(current: int, total: int) -> None:
                progress.update(task, completed=current)

            embedded = embedder.embed_batch(stale, batch_size=batch_size or cfg.batch_size, progress_callback=_cb)

        with out.status(f"Upserting {len(embedded)} items to SQLite…"):
            store.upsert(embedded, batch_size=cfg.upsert_batch_size)
    return UpsertSummary(
        upserted=len(embedded) + len(unchanged),
        embedded=len(embedded),
        unchanged=len(unchanged),
        total=store.collection_info()["points_count"],
    )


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
        res = embed_and_upsert(items, cfg, batch_size, out, reset=reset)
    except Exception as e:
        logger.debug("ingest failed", exc_info=True)
        fail(ExitCode.STORE_ERROR, f"ingest failed: {e}", as_json)

    if as_json:
        emit_json(
            {
                "ingested": res.upserted,
                "embedded": res.embedded,
                "unchanged": res.unchanged,
                "skipped": len(skipped),
                "total": res.total,
            }
        )
    else:
        out.print(
            f"[bold green]✓ Done.[/bold green] Upserted {res.upserted} items "
            f"({res.embedded} embedded, {res.unchanged} unchanged).  Store now has {res.total} total items."
        )


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    ingest()
