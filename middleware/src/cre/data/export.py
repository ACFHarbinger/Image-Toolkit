"""
Phase 1 — Export the SQLite store back to a JSON file.

Usage:
    recommend export --output data/backup.json [--limit N] [--json]
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import click

from middleware.src.cre.cli.exit_codes import ExitCode, emit_json, fail, human_console, json_option
from middleware.src.cre.core.config import get_settings
from middleware.src.cre.data.store import SQLiteStore

logger = logging.getLogger(__name__)


@click.command()
@click.option(
    "--output",
    "-o",
    "output_path",
    required=True,
    type=click.Path(),
    help="Destination JSON file.",
)
@click.option("--limit", default=10_000, show_default=True, help="Maximum items to export.")
@json_option
def export(output_path: str, limit: int, as_json: bool) -> None:
    """Export the SQLite store back to a JSON file."""
    cfg = get_settings()
    out = human_console(as_json)
    dest = Path(output_path)

    out.rule("[bold cyan]Recommendation Engine — Export[/bold cyan]")

    try:
        with out.status("Fetching items from SQLite…"):
            rows = SQLiteStore(cfg).fetch_filtered(limit=limit)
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
