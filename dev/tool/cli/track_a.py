"""Track A CLI verbs: export, diff, resolve-offset, prune, repro (A2/A4/A5).

Kept in a separate module so the canonical CLI (cli/parser.py) stays a thin
dispatcher. Each command takes the parsed argparse Namespace and returns an
int exit code.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

from ..model import list_sessions, open_session


def _resolve_session_path(args: Any) -> Optional[Path]:
    if getattr(args, "path", None):
        return Path(args.path)
    if getattr(args, "pid", None):
        session = open_session(pid=args.pid)
        return session.path if session is not None else None
    sessions = list_sessions()
    return sessions[-1] if sessions else None


# ---------------------------------------------------------------------------
# export (A2)
# ---------------------------------------------------------------------------


def cmd_export(args: Any) -> int:
    from ..export import export_session

    path = _resolve_session_path(args)
    if path is None:
        print("No telemetry session found.", file=sys.stderr)
        return 1
    session = open_session(path=path)
    text = export_session(session, fmt=args.format, out=(Path(args.out) if args.out else None))
    if not args.out:
        print(text)
    return 0


# ---------------------------------------------------------------------------
# diff (A2/A5)
# ---------------------------------------------------------------------------


def cmd_diff(args: Any) -> int:
    from ..queries import diff_sessions, format_diff

    a = open_session(path=Path(args.a))
    b = open_session(path=Path(args.b))
    diff = diff_sessions(a, b)
    if args.json:
        print(json.dumps(diff, indent=2))
    else:
        print(format_diff(diff))
    return 0


# ---------------------------------------------------------------------------
# rss (A5)
# ---------------------------------------------------------------------------


def cmd_rss(args: Any) -> int:
    """RSS trajectory across an investigation's linked sessions (or given files)."""
    from ..queries.rss import format_rss_report, investigation_rss, rss_across

    if args.session:
        report = rss_across(open_session(path=Path(p)) for p in args.session)
    elif args.investigation:
        from ..host.store import WorkspaceStore

        store = WorkspaceStore(root=Path(args.workspace) if getattr(args, "workspace", None) else None)
        try:
            inv = store.open_investigation(args.investigation)
        except FileNotFoundError as err:
            print(f"rss: {err}", file=sys.stderr)
            return 1
        report = investigation_rss(inv)
    else:
        print("rss requires an investigation name or --session PATH", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2) if args.json else format_rss_report(report))
    return 0


# ---------------------------------------------------------------------------
# resolve-offset (A2)
# ---------------------------------------------------------------------------


def _print_resolved(lib: str, offset: int) -> None:
    from resolve_qt_offset import find_library, resolve

    try:
        lib_path = find_library(lib)
    except FileNotFoundError as exc:
        print(f"{lib}+{hex(offset)}: {exc}", file=sys.stderr)
        return
    result = resolve(lib_path, offset)
    if result is None:
        print(f"{lib}+{hex(offset)}: no symbol at or before this offset")
    else:
        _addr, demangled, delta = result
        print(f"{lib}+{hex(offset)} -> {demangled} + {hex(delta)}")


def cmd_resolve_offset(args: Any) -> int:
    from resolve_qt_offset import extract_frames_from_hs_err

    if args.hs_err:
        frames = extract_frames_from_hs_err(Path(args.hs_err))
        for lib, offset in frames:
            _print_resolved(lib, offset)
        return 0
    if args.frame and "+" in args.frame:
        lib, offset_str = args.frame.rsplit("+", 1)
        _print_resolved(lib, int(offset_str, 16))
        return 0
    print("provide a FRAME (lib.so+0xOFF) or --hs-err PATH", file=sys.stderr)
    return 1


# ---------------------------------------------------------------------------
# prune (A2)
# ---------------------------------------------------------------------------


def cmd_prune(args: Any) -> int:
    sessions = list_sessions()
    keep = args.keep
    removed = 0
    if keep is not None and keep >= 0 and len(sessions) > keep:
        for path in sessions[:-keep]:
            path.unlink(missing_ok=True)
            removed += 1
    print(f"pruned {removed} session(s); {max(0, len(sessions) - removed)} remain")
    return 0


# ---------------------------------------------------------------------------
# repro (A4)
# ---------------------------------------------------------------------------


def cmd_repro(args: Any) -> int:  # noqa: C901
    """Run a command or named scenario under telemetry (optionally gdb), then write an
    investigation summarizing the run (session path, orphans, overlaps,
    natural-language hypothesis, gdb frames)."""
    from ..host.scenarios import REPO_ROOT, get_scenario, list_scenarios
    from ..host.store import WorkspaceStore

    telemetry_dir = Path(args.telemetry_dir) if getattr(args, "telemetry_dir", None) else None

    if getattr(args, "from_bundle", None):
        # D5 replay: re-run the captured command from a bundle artifact
        # under the same telemetry, writing a new investigation.
        from ..host.bundle import replay_bundle

        root = Path(args.workspace) if getattr(args, "workspace", None) else None
        store = WorkspaceStore(root=root)
        try:
            result = replay_bundle(Path(args.from_bundle), store, telemetry_dir=telemetry_dir)
        except (FileNotFoundError, ValueError) as err:
            print(f"replay failed: {err}", file=sys.stderr)
            return 2
        print(f"replayed: {' '.join(result['command'])}")
        print(f"  exit: {result['exit_code']}")
        print(f"  session: {result.get('session') or '(none written)'}")
        print(f"  investigation: {result['root']}")
        if result.get("stderr_tail"):
            print(f"  stderr tail: {result['stderr_tail']!r}")
        return 0

    if getattr(args, "list_scenarios", False):
        print("Available Reproduction Scenarios:")
        for s in list_scenarios():
            tags_str = f"[{', '.join(s.tags)}]" if s.tags else ""
            print(f"  {s.name:22} {tags_str:20} {s.description}")
            print(f"    cmd: {' '.join(s.command)}")
        return 0

    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]

    cwd: Optional[str] = None
    scenario_name = args.scenario
    if not cmd and scenario_name:
        sc = get_scenario(scenario_name)
        if sc:
            cmd = sc.command
            cwd = str(REPO_ROOT)
            print(f"Running catalog scenario '{scenario_name}': {' '.join(cmd)}")
        else:
            print(f"Unknown scenario '{scenario_name}'. Use 'tool repro --list-scenarios' to list.", file=sys.stderr)
            return 2

    if not cmd:
        print(
            "repro requires a command or scenario (tool repro --scenario <NAME> OR tool repro -- CMD ARGS...)",
            file=sys.stderr,
        )
        return 2

    env = os.environ.copy()
    env["IMAGE_TOOLKIT_TELEMETRY"] = "1"
    before = time.time()

    gdb_output = ""
    try:
        if args.gdb:
            from ..host.gdbwrap import run_under_gdb

            run = run_under_gdb(cmd, env, cwd=cwd)
            exit_code, stdout, stderr = run.exit_code, run.stdout, run.stderr
            if run.gdb_available:
                gdb_output = run.output
            else:
                print("repro: gdb not installed; ran without a backtrace", file=sys.stderr)
        else:
            proc = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, text=True)
            exit_code, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
    except OSError as err:
        print(f"repro: cannot run {cmd[0]!r}: {err}", file=sys.stderr)
        return 2
    if stdout:
        print(stdout, end="")
    if stderr:
        print(stderr, end="", file=sys.stderr)

    # newest session written since we started
    sessions = [s for s in list_sessions(telemetry_dir) if s.stat().st_mtime >= before]
    session_path = sessions[-1] if sessions else None
    session = open_session(path=session_path) if session_path is not None else None
    summary = _summarize(session, session_path, exit_code, gdb_output)

    root = Path(args.workspace) if getattr(args, "workspace", None) else None
    store = WorkspaceStore(root=root)
    name = scenario_name or f"repro-{int(time.time())}"
    try:
        inv = store.create_investigation(name)
    except FileExistsError:
        inv = store.open_investigation(name)
    # Notes ship in every bundle while gdb captures stay local (D20): the
    # top frame gets its own author so bundles drop it unless captures are
    # included.
    from ..host.bundle import GDB_NOTE_AUTHOR
    from ..host.gdbwrap import signal_frames

    for line in _summarize(session, session_path, exit_code, gdb_output, frame_limit=0).splitlines():
        if line.strip():
            inv.append_note(line, author="tool.repro")
    for frame in signal_frames(gdb_output, limit=1) if gdb_output else []:
        inv.append_note(f"gdb top frame: {frame[:200]}", author=GDB_NOTE_AUTHOR)
    if session_path is not None:
        inv.link_session(str(session_path))
    if gdb_output:
        gdb_path = inv.root / "gdb-backtrace.txt"
        gdb_path.write_text(gdb_output, encoding="utf-8")

    # D5: write a run sidecar so this investigation bundles with a working
    # repro.sh. Next to the session when one exists (D1 convention),
    # otherwise inside the investigation folder itself.
    from ..host.git import git_state
    from ..host.runner import RunRecord, _write_run_manifest, env_snapshot

    run_cwd = cwd or os.getcwd()
    record = RunRecord(
        verb="repro",
        command=list(cmd),
        cwd=run_cwd,
        exit_code=exit_code,
        started_at=before,
        ended_at=time.time(),
        env=env_snapshot(env),
        git=git_state(Path(run_cwd)),
        session_path=str(session_path) if session_path else None,
    )
    inv.attach_git(record.git)
    if session_path is not None:
        _write_run_manifest(session_path, record)
    else:
        payload = {
            "format": "tool.session",
            "version": 1,
            "session": None,
            "run": record.to_dict(),
        }
        (inv.root / "repro.run.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print(summary)
    print(f"investigation: {inv.root}")
    if getattr(args, "tui", False):
        _open_crash_view(session, gdb_output)
    return 0


def _open_crash_view(session: Any, gdb_output: str) -> None:
    """Render ``tui --view crash`` for the run just captured (static, so CI-safe)."""
    if session is None:
        print("no telemetry session to open in the crash view", file=sys.stderr)
        return
    from rich.console import Console

    from ..ui.app import render_session_view

    Console().print(render_session_view(session, "crash", gdb_trace=gdb_output or None))


def _summarize(
    session: Any,
    session_path: Optional[Path],
    exit_code: int,
    gdb_output: str,
    frame_limit: int = 12,
) -> str:
    from ..host.gdbwrap import parse_inferior_status, signal_frames
    from ..queries.hypothesis import generate_hypothesis

    lines = [f"repro exit={exit_code}"]
    if session is None:
        lines.append("no new telemetry session written")
    else:
        lines.append(f"session: {session_path}")
        lines.append(f"  events={len(session.events)} threads={len(session.thread_ids())}")
        orphaned = session.orphaned_spans()
        lines.append(f"  orphaned_spans={len(orphaned)}")
        for span in orphaned[:10]:
            lines.append(f"    {span}")
        overlaps = session.overlapping_windows()
        lines.append(f"  overlapping_windows={len(overlaps)}")
    if gdb_output:
        _code, sig = parse_inferior_status(gdb_output)
        lines.append(f"gdb: caught {sig}" if sig else "gdb: no signal caught")
        frames = signal_frames(gdb_output, limit=frame_limit)
        if frames:
            lines.append("gdb frames (signal thread):")
            lines.extend(f"    {frame[:200]}" for frame in frames)

    # Natural-language root cause hypothesis
    hypothesis = generate_hypothesis(session, exit_code, gdb_output)
    lines.append("\nHypothesis & Diagnosis:")
    lines.append(hypothesis)

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# parser wiring
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# bundle (D5, #391)
# ---------------------------------------------------------------------------


def cmd_bundle(args: Any) -> int:
    """Bundle one investigation into a portable D5 artifact.

    Emits <name>.zip (or a folder with --no-zip) containing manifest,
    notes, run.json (code version + run config) and repro.sh; telemetry
    JSONL, run sidecars and the gdb backtrace are only included with
    --include-captures (D20 redaction).
    """
    from ..host.bundle import build_bundle
    from ..host.store import WorkspaceStore

    root = Path(args.workspace) if getattr(args, "workspace", None) else None
    store = WorkspaceStore(root=root)
    dest = Path(args.out) if getattr(args, "out", None) else Path.cwd()
    try:
        result = build_bundle(
            store,
            args.investigation,
            include_captures=args.include_captures,
            dest_dir=dest,
            zip_out=not getattr(args, "no_zip", False),
        )
    except FileNotFoundError as err:
        print(f"bundle failed: {err}", file=sys.stderr)
        return 1
    print(f"bundle: {result.path}")
    print(f"  investigation: {result.investigation}")
    print(f"  sessions linked: {result.n_sessions}")
    print(f"  repro command: {' '.join(result.command) or '(none captured)'}")
    git = result.git or {}
    if git.get("commit"):
        dirty = f" dirty={git.get('dirty_hash')}" if git.get("dirty") else ""
        print(f"  code version: {git.get('branch')}@{git['commit'][:12]}{dirty}")
    else:
        print("  code version: (not recorded)")
    print(
        f"  captures included: {result.n_captures} (--include-captures)"
        if result.include_captures
        else "  captures: excluded (D20 redaction; use --include-captures)"
    )
    return 0


def add_parsers(sub) -> None:
    p_export = sub.add_parser("export", help="Export a session (json|csv|html)")
    p_export.add_argument("path", nargs="?", help="Telemetry JSONL file")
    p_export.add_argument("--pid", type=int, default=None, help="Session pid")
    p_export.add_argument("--format", choices=["json", "csv", "html"], default="json")
    p_export.add_argument("--out", default=None, help="Write to this path instead of stdout")

    p_diff = sub.add_parser("diff", help="Diff two sessions")
    p_diff.add_argument("a", help="First telemetry JSONL file")
    p_diff.add_argument("b", help="Second telemetry JSONL file")
    p_diff.add_argument("--json", action="store_true", help="Machine-readable")

    p_rss = sub.add_parser("rss", help="RSS trajectory across an investigation's sessions (A5)")
    p_rss.add_argument("investigation", nargs="?", help="Investigation name")
    p_rss.add_argument(
        "--session", action="append", default=[], help="Telemetry JSONL file instead of an investigation (repeatable)"
    )
    p_rss.add_argument("--json", action="store_true", help="Machine-readable")

    p_ro = sub.add_parser("resolve-offset", help="Resolve lib.so+0xOFF to a symbol")
    p_ro.add_argument("frame", nargs="?", help="e.g. libQt6Core.so.6+0x1e74d5")
    p_ro.add_argument("--hs-err", default=None, help="Scan an hs_err/gdb log for frames")

    p_prune = sub.add_parser("prune", help="Remove old sessions, keep the newest N")
    p_prune.add_argument("--keep", type=int, default=20, help="Keep the newest N (default 20)")

    p_repro = sub.add_parser("repro", help="Run a command under telemetry and summarize (A4)")
    p_repro.add_argument("--scenario", default=None, help="Scenario or investigation name")
    p_repro.add_argument("--list-scenarios", action="store_true", help="List all catalogued reproduction scenarios")
    p_repro.add_argument(
        "--gdb", action="store_true", help="Run under gdb (stop on SIGABRT/SIGSEGV, all-thread backtrace)"
    )
    p_repro.add_argument("--tui", action="store_true", help="Then open the result in `tui --view crash`")
    p_repro.add_argument(
        "--from-bundle",
        default=None,
        metavar="ARTIFACT",
        help="Replay a D5 bundle artifact (zip or folder) instead of running a new command (#391)",
    )
    p_repro.add_argument("cmd", nargs=argparse.REMAINDER, help="Command + args to run")

    p_bundle = sub.add_parser("bundle", help="One-click investigation bundle (D5, #391)")
    p_bundle.add_argument("investigation", help="Investigation name to bundle")
    p_bundle.add_argument(
        "--include-captures",
        action="store_true",
        help="Include telemetry JSONL, run sidecars and gdb backtrace (D20 redaction: off by default)",
    )
    p_bundle.add_argument("--out", default=None, help="Output directory for the artifact (default: cwd)")
    p_bundle.add_argument("--no-zip", action="store_true", help="Emit a folder instead of a zip")
    return None


__all__ = [
    "add_parsers",
    "cmd_bundle",
    "cmd_diff",
    "cmd_export",
    "cmd_prune",
    "cmd_repro",
    "cmd_resolve_offset",
    "cmd_rss",
]
