"""Exit codes and machine-output helpers shared by every `recommend` command."""

from __future__ import annotations

import json
import sys
from enum import IntEnum
from typing import Any, NoReturn

import click
from rich.console import Console


class ExitCode(IntEnum):
    OK = 0
    EMPTY = 1  # query found nothing, or the id to delete does not exist
    BAD_INPUT = 2  # usage error, unreadable input file, no valid items
    STORE_ERROR = 3  # store, model or pipeline failure


def human_console(as_json: bool) -> Console:
    """Progress and status text; on stderr under --json so stdout stays pure JSON."""
    return Console(stderr=as_json)


def emit_json(payload: Any) -> None:
    click.echo(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def fail(code: ExitCode, message: str, as_json: bool) -> NoReturn:
    """Report *message* (JSON object on stdout under --json, else stderr) and exit."""
    if as_json:
        emit_json({"error": message, "exit_code": int(code)})
    else:
        # soft_wrap keeps the message greppable. Rich's hard fold drops the
        # space it wraps on, so "invalid JSON" became "invalidJSON" in capture.
        Console(stderr=True).print(f"[red]Error:[/red] {message}", soft_wrap=True)
    sys.exit(int(code))


def json_option(f: Any) -> Any:
    return click.option(
        "--json",
        "as_json",
        is_flag=True,
        default=False,
        help="Print a machine-readable JSON summary on stdout (progress goes to stderr).",
    )(f)
