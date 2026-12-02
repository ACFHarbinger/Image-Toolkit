"""Track D CLI: D1 runner verbs and D2 benchmark A/B (not a winner claim)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..host.git import git_state
from ..plugins.benchmarks import BenchmarksPlugin


def _collect_images(run: Dict[str, Any]) -> List[str]:
    found: List[str] = []
    for key in ("output_path", "image_path", "result_path", "png"):
        val = run.get(key)
        if isinstance(val, str) and val:
            found.append(val)
    datasets = run.get("datasets")
    if isinstance(datasets, list):
        for ds in datasets:
            if not isinstance(ds, dict):
                continue
            for key in (
                "output_path",
                "asp_path",
                "scans_path",
                "image",
                "raw_asp",
                "safe_asp",
            ):
                val = ds.get(key)
                if isinstance(val, str) and val:
                    found.append(val)
    return found


def _annotations(run: Dict[str, Any]) -> Any:
    for key in ("human", "annotations", "evaluations", "human_ratings"):
        if key in run:
            return run[key]
    return None


def _resolve_run(arg: str, repo_root: Path) -> Path:
    path = Path(arg)
    if path.is_file():
        return path
    plugin = BenchmarksPlugin()

    class _Store:
        def __init__(self, root: Path) -> None:
            self.repo_root = root

    for art in plugin.artifacts(_Store(repo_root)):
        if art.name == arg or (art.path and art.path.name == arg):
            return Path(art.path)
    raise FileNotFoundError(f"benchmark run not found: {arg}")


def compare_benchmarks(path_a: Path, path_b: Path, *, cwd: Optional[Path] = None) -> Dict[str, Any]:
    """Evidence bundle for two runs. Does not declare a winner (D36)."""
    plugin = BenchmarksPlugin()
    run_a = plugin.load_run(path_a)
    run_b = plugin.load_run(path_b)
    metrics = plugin.compare_runs(run_a, run_b)
    return {
        "format": "tool.bench.compare",
        "version": 1,
        "declaration": (
            "Evidence only. Metric deltas are not a winner claim; human ratings outrank automated numbers."
        ),
        "a": {
            "id": path_a.name,
            "path": str(path_a),
            "metadata": run_a.get("metadata", {}),
            "config": run_a.get("config") or run_a.get("metadata", {}),
            "images": _collect_images(run_a),
            "annotations": _annotations(run_a),
        },
        "b": {
            "id": path_b.name,
            "path": str(path_b),
            "metadata": run_b.get("metadata", {}),
            "config": run_b.get("config") or run_b.get("metadata", {}),
            "images": _collect_images(run_b),
            "annotations": _annotations(run_b),
        },
        "metrics": metrics.get("deltas", {}),
        "git": git_state(cwd),
    }


def format_compare(report: Dict[str, Any]) -> str:
    lines = [
        "Benchmark A/B evidence (not a winner declaration)",
        report["declaration"],
        f"A  {report['a']['id']}  {report['a']['path']}",
        f"B  {report['b']['id']}  {report['b']['path']}",
    ]
    git = report.get("git") or {}
    if git.get("commit"):
        dirty = f" dirty={git.get('dirty_hash')}" if git.get("dirty") else ""
        lines.append(f"git  {git.get('branch')}@{git.get('commit')[:12]}{dirty}")
    for _key, item in (report.get("metrics") or {}).items():
        lines.append(
            f"  {item['label']}: {item['val_a']} -> {item['val_b']}  "
            f"delta={item['delta']:+} ({item['pct_change']:+.1f}%)"
        )
    for side in ("a", "b"):
        images = report[side]["images"]
        if images:
            lines.append(f"{side} images: {', '.join(images[:6])}")
        ann = report[side]["annotations"]
        if ann is not None:
            lines.append(f"{side} annotations: present")
    return "\n".join(lines)


def cmd_bench(args: Any) -> int:
    if getattr(args, "bench_command", None) == "run":
        return _run_bench_subset(args)
    if getattr(args, "bench_command", None) != "compare":
        print("usage: bench compare A B | bench run SUBSET", file=sys.stderr)
        return 2
    repo = Path.cwd()
    try:
        path_a = _resolve_run(args.a, repo)
        path_b = _resolve_run(args.b, repo)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    report = compare_benchmarks(path_a, path_b, cwd=repo)
    if getattr(args, "investigation", None):
        from ..host.store import WorkspaceStore

        store = WorkspaceStore(root=Path(args.workspace) if args.workspace else None)
        try:
            inv = store.open_investigation(args.investigation)
        except FileNotFoundError:
            inv = store.create_investigation(args.investigation)
        inv.attach_git(report["git"])
        inv.append_note(format_compare(report), "devtool-bench-compare")
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    print(format_compare(report))
    return 0


def add_parsers(sub) -> None:
    p_bench = sub.add_parser("bench", help="Benchmark review (D2)")
    bench_sub = p_bench.add_subparsers(dest="bench_command")
    p_cmp = bench_sub.add_parser("compare", help="A/B evidence for two runs (not a winner)")
    p_cmp.add_argument("a", help="Path or artifact name of run A")
    p_cmp.add_argument("b", help="Path or artifact name of run B")
    p_cmp.add_argument("--json", action="store_true")
    p_cmp.add_argument(
        "--investigation",
        default=None,
        help="Stamp git provenance + note onto this investigation",
    )

    p_run = bench_sub.add_parser("run", help="Run a fixed benchmark subset under telemetry (D1)")
    p_run.add_argument("subset", nargs="?", choices=sorted(BENCH_SUBSETS), help="Named subset")
    p_run.add_argument("--list", action="store_true", help="List the subsets and their commands")
    _add_runner_args(p_run)

    # D1 runner verbs: explicit only (D27), no arbitrary shell.
    for verb, help_text in (
        ("build", "Run the project build under telemetry (D1)"),
        ("test", "Run pytest on middleware/test and gui/test (or PATHs) under telemetry (D1)"),
        ("app", "Launch the desktop app under telemetry (D1)"),
    ):
        p = sub.add_parser(verb, help=help_text)
        if verb == "test":
            p.add_argument("paths", nargs="*", metavar="PATH", help="Test paths under the repo (default: all)")
        _add_runner_args(p)


def _add_runner_args(p) -> None:
    p.add_argument("--json", action="store_true", help="Machine-readable RunRecord")
    p.add_argument(
        "--channel",
        "--channels",
        dest="channel",
        action="append",
        default=[],
        metavar="NAME=on|off",
        help="Override capture channels (D28), comma-separable: command_env, git, stdout_stderr, "
        "telemetry, system, process_tree, screenshots. Repeatable; defaults come "
        "from the workspace settings.",
    )
    p.add_argument("--timeout", type=float, default=None, metavar="S", help="Kill the run after S seconds (a hang)")
    p.add_argument("--sample-interval", type=float, default=1.0, metavar="S", help="System channel sampling period")


# Repo root: cwd for every runner verb (the justfile lives here).
REPO_ROOT = Path(__file__).resolve().parents[3]

_ASP_SMOKE_CASES = ("asp_test04", "asp_test08", "asp_test09", "asp_test27", "asp_test57")

# Fixed subsets only: never the full corpus (AGENTS.md resource rule).
# smoke_v1 is spelled out because bench_anime_stitch --slice imports a
# module that does not resolve.
BENCH_SUBSETS = {
    "asp-one": ["just", "asp-benchmark-tests", "asp_test04"],
    "asp-smoke": ["just", "asp-benchmark-tests", *_ASP_SMOKE_CASES],
}


def _runner_commands(verb: str, paths: Optional[List[str]] = None) -> list:
    """Fixed command for each explicit verb (no arbitrary shell)."""
    if verb == "test":
        return [sys.executable, "-m", "pytest", *(paths or ["middleware/test", "gui/test"]), "-q"]
    return {
        "build": ["just", "build-base"],
        "app": ["just", "python"],
    }[verb]


def _check_test_paths(paths: List[str]) -> Optional[str]:
    """Paths must be relative files/dirs inside the repo, not pytest options."""
    for raw in paths:
        if raw.startswith("-"):
            return f"not a test path: {raw!r} (options are not passed through)"
        target = (REPO_ROOT / raw).resolve()
        if not target.is_relative_to(REPO_ROOT) or not target.exists():
            return f"no such test path in the repo: {raw!r}"
    return None


def cmd_build(args: Any) -> int:
    return _run_verb(args, "build", _runner_commands("build"))


def cmd_test(args: Any) -> int:
    paths = list(getattr(args, "paths", None) or [])
    error = _check_test_paths(paths)
    if error:
        print(error, file=sys.stderr)
        return 2
    return _run_verb(args, "test", _runner_commands("test", paths))


def cmd_app(args: Any) -> int:
    return _run_verb(args, "app", _runner_commands("app"), capture_output=False)


def _run_bench_subset(args: Any) -> int:
    if getattr(args, "list", False) or not getattr(args, "subset", None):
        for name, command in sorted(BENCH_SUBSETS.items()):
            print(f"{name:10} {' '.join(command)}")
        return 0 if getattr(args, "list", False) else 2
    return _run_verb(args, "bench", list(BENCH_SUBSETS[args.subset]))


def _load_channels(args: Any) -> Dict[str, bool]:
    from ..host.runner import resolve_channels
    from ..host.store import WorkspaceStore

    root = Path(args.workspace) if getattr(args, "workspace", None) else None
    settings = WorkspaceStore(root=root).load_settings()
    return resolve_channels(settings, getattr(args, "channel", None) or ())


def _run_verb(args: Any, verb: str, command: List[str], *, capture_output: bool = True) -> int:
    from ..host import runner

    try:
        channels = _load_channels(args)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    record = runner.run_workflow(
        verb,
        command,
        cwd=REPO_ROOT,
        capture_output=capture_output,
        channels=channels,
        timeout=getattr(args, "timeout", None),
        sample_interval=getattr(args, "sample_interval", 1.0) or 1.0,
    )
    if getattr(args, "json", False):
        print(json.dumps(record.to_dict(), indent=2))
    else:
        # Captured output is echoed after the run so failures stay visible.
        if record.stdout:
            print(record.stdout, end="" if record.stdout.endswith("\n") else "\n")
        if record.stderr:
            print(record.stderr, end="" if record.stderr.endswith("\n") else "\n", file=sys.stderr)
        status = "timed out" if record.timed_out else f"exit={record.exit_code}"
        print(f"{verb} {status} session={record.session_path or 'none'}")
        print(f"  command: {' '.join(record.command)}")
        print(f"  cwd: {record.cwd}")
        off = [k.split(".", 1)[1] for k, v in record.channels.items() if not v]
        if off:
            print(f"  channels off: {', '.join(off)}")
        if record.system and record.system.get("peak_rss_mb") is not None:
            print(f"  peak RSS: {record.system['peak_rss_mb']} MB over {len(record.system['samples'])} samples")
        if record.process_tree is not None:
            print(f"  processes seen: {len(record.process_tree)}")
        for note in record.notes:
            print(f"  note: {note}")
    # A timeout has no meaningful returncode (the tree was killed).
    return 124 if record.timed_out else record.exit_code


__all__ = [
    "add_parsers",
    "cmd_app",
    "cmd_bench",
    "cmd_build",
    "cmd_test",
    "BENCH_SUBSETS",
    "compare_benchmarks",
    "format_compare",
]
