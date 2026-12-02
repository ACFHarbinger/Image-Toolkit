"""
CLI entry point for the Recommendation Engine (console script `recommend`).

Commands
--------
recommend ingest  --input FILE [--batch-size N] [--reset] [--json]
recommend sync    --input FILE [--batch-size N] [--json]
recommend export  --output FILE [--limit N] [--json]
recommend delete  ITEM_ID [--yes] [--json]
recommend info    [--json]
recommend query   TEXT [--top-k N] [--format table|json | --json] [--rerank]
                  [--no-explain] [--no-history]

Exit codes (every command)
--------------------------
0  success
1  nothing found: query returned no results, or delete's id is not in the store
2  bad input: usage error, unreadable input file, or no valid items in it
3  store, model or pipeline failure

With --json, stdout carries exactly one JSON document (the result, or
{"error": ..., "exit_code": n} on failure); progress goes to stderr.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Optional

import click
from rich.console import Console

from middleware.src.cre.cli.exit_codes import ExitCode, emit_json, fail, human_console, json_option
from middleware.src.cre.data.export import export
from middleware.src.cre.data.ingest import embed_and_upsert, ingest, validate_input

console = Console()


@click.group()
@click.option("-v", "--verbose", is_flag=True, default=False, help="Enable DEBUG logging (stderr).")
def cli(verbose: bool) -> None:
    """Personal media recommendation engine — local-first, BGE-M3 + SQLite."""
    level = logging.DEBUG if verbose else logging.WARNING
    logging.basicConfig(
        level=level,
        format="%(levelname)-8s %(name)s: %(message)s",
    )


# ---- Phase 1 commands ------------------------------------------------

cli.add_command(ingest)
cli.add_command(export)


# ---- Phase 9 — sync --------------------------------------------------


@cli.command()
@click.option(
    "--input",
    "-i",
    "input_path",
    required=True,
    type=click.Path(exists=True),
    help="JSON file with items to add or update.",
)
@click.option(
    "--batch-size",
    "-b",
    default=None,
    type=click.IntRange(min=1),
    help="Embedding batch size; reduce if OOM.  [default: BATCH_SIZE]",
)
@json_option
def sync(input_path: str, batch_size: Optional[int], as_json: bool) -> None:
    """
    Incrementally upsert items from a JSON file.

    Items are matched by id: existing items are updated in place, new
    items are added, items not in the file are left untouched. Only items
    whose embedded text changed are re-embedded.
    """
    from middleware.src.cre.core.config import get_settings

    cfg = get_settings()
    out = human_console(as_json)
    items, skipped = validate_input(Path(input_path), out, as_json)
    try:
        res = embed_and_upsert(items, cfg, batch_size, out)
    except Exception as e:
        logging.getLogger(__name__).debug("sync failed", exc_info=True)
        fail(ExitCode.STORE_ERROR, f"sync failed: {e}", as_json)

    if as_json:
        emit_json(
            {
                "synced": res.upserted,
                "embedded": res.embedded,
                "unchanged": res.unchanged,
                "skipped": len(skipped),
                "total": res.total,
            }
        )
    else:
        out.print(
            f"[bold green]✓[/bold green] Synced {res.upserted} items "
            f"({res.embedded} embedded, {res.unchanged} unchanged). Store: {res.total} total."
        )


# ---- Phase 9 — delete ------------------------------------------------


@cli.command()
@click.argument("item_id")
@click.option("--yes", "-y", is_flag=True, default=False, help="Skip confirmation prompt.")
@json_option
def delete(item_id: str, yes: bool, as_json: bool) -> None:
    """Remove a single item from the store by UUID (exit 1 when it is not there)."""
    from middleware.src.cre.core.config import get_settings
    from middleware.src.cre.data.store import SQLiteStore

    if not yes:
        click.confirm(f"Delete item {item_id!r} from the store?", abort=True, err=True)

    try:
        removed = SQLiteStore(get_settings()).delete(item_id)
    except Exception as e:
        fail(ExitCode.STORE_ERROR, f"delete failed: {e}", as_json)

    if as_json:
        emit_json({"id": item_id, "deleted": removed > 0})
    elif removed:
        console.print(f"[green]✓[/green] Deleted {item_id!r}.")
    else:
        Console(stderr=True).print(f"[yellow]No item {item_id!r} in the store.[/yellow]")
    if not removed:
        sys.exit(ExitCode.EMPTY)


# ---- Phase 6 — info --------------------------------------------------


@cli.command()
@json_option
def info(as_json: bool) -> None:
    """Show store statistics and configuration."""
    from middleware.src.cre.core.config import get_settings
    from middleware.src.cre.data.store import SQLiteStore

    cfg = get_settings()
    try:
        data = SQLiteStore(cfg).collection_info()
    except Exception as e:
        fail(ExitCode.STORE_ERROR, str(e), as_json)

    if as_json:
        emit_json(
            {
                "storage": data["storage"],
                "items": data["points_count"],
                "settings": cfg.model_dump(exclude={"anthropic_api_key"}),
                "anthropic_api_key_set": bool(cfg.anthropic_api_key),
            }
        )
        return
    console.print(f"[bold]Storage     :[/bold] {data['storage']}")
    console.print(f"[bold]Items       :[/bold] {data['points_count']}")
    console.print(f"[bold]Embed model :[/bold] {cfg.embed_model}")
    console.print(f"[bold]Claude model:[/bold] {cfg.claude_model}")
    console.print(f"[bold]Fusion      :[/bold] {cfg.fusion_method.upper()} (k={cfg.rrf_k})")
    console.print(f"[bold]λ recency   :[/bold] {cfg.lambda_recency}")


# ---- Phase 6 — query -------------------------------------------------


@cli.command()
@click.argument("query_text")
@click.option(
    "--top-k",
    "-k",
    default=None,
    type=click.IntRange(min=1),
    help="Number of results to return (default: DEFAULT_TOP_K from config).",
)
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["table", "json"]),
    default="table",
    show_default=True,
    help="Output format.",
)
@json_option
@click.option(
    "--rerank",
    is_flag=True,
    default=False,
    help="Apply cross-encoder reranker (Phase 8, slower but more precise).",
)
@click.option(
    "--no-explain",
    is_flag=True,
    default=False,
    help="Skip LLM explanation generation (faster).",
)
@click.option(
    "--no-history",
    is_flag=True,
    default=False,
    help="Disable watch-history implicit feedback boost.",
)
def query(
    query_text: str,
    top_k: Optional[int],
    fmt: str,
    as_json: bool,
    rerank: bool,
    no_explain: bool,
    no_history: bool,
) -> None:
    """Run the full recommendation pipeline for QUERY_TEXT (exit 1 when nothing matches)."""
    from middleware.src.cre.cli.output import print_table, to_json
    from middleware.src.cre.core.config import get_settings
    from middleware.src.cre.search.pipeline import RecommendationPipeline

    as_json = as_json or fmt == "json"
    if not query_text.strip():
        fail(ExitCode.BAD_INPUT, "QUERY_TEXT is empty", as_json)

    try:
        with human_console(as_json).status("[cyan]Running recommendation pipeline…[/cyan]"):
            pipeline = RecommendationPipeline(
                top_k=top_k,
                use_reranker=rerank,
                explain=not no_explain,
                use_history=not no_history,
                settings=get_settings(),
            )
            results = pipeline.run(query_text)
    except Exception as e:
        logging.getLogger(__name__).debug("query failed", exc_info=True)
        fail(ExitCode.STORE_ERROR, f"query failed: {e}", as_json)

    if as_json:
        click.echo(to_json(results))
    elif results:
        console.rule(f"[bold cyan]Results for: {query_text!r}[/bold cyan]")
        print_table(results)
    else:
        console.print("[yellow]No results found for this query.[/yellow]")
    if not results:
        sys.exit(ExitCode.EMPTY)


if __name__ == "__main__":
    cli()
