"""gdb wrap for ``devtool repro --gdb`` (A4).

Stops on SIGABRT and SIGSEGV (as dev/run_with_gdb.sh does since #435: with
no embedded JVM left, a SIGSEGV is a real fault), prints the signal thread's
backtrace and then every thread's. gdb exits 0 whatever the inferior did, so
the inferior's status is parsed back out of gdb's own messages.
"""

from __future__ import annotations

import re
import shutil
import signal
import subprocess
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

SIGNAL_THREAD_MARK = "===== devtool: signal thread backtrace ====="
ALL_THREADS_MARK = "===== devtool: all-thread backtrace ====="

_SIGNAL_RE = re.compile(r"Program (?:received|terminated with) signal (SIG[A-Z0-9]+)")
# gdb prints the exit status in octal: sys.exit(10) shows as "code 012".
_EXIT_CODE_RE = re.compile(r"\[Inferior \d+ \(process \d+\) exited with code ([0-7]+)\]")
_EXIT_OK_RE = re.compile(r"\[Inferior \d+ \(process \d+\) exited normally\]")
_FRAME_RE = re.compile(r"^#\d+\s")


@dataclass
class GdbRun:
    """Outcome of one command run under gdb (or plainly, if gdb is missing)."""

    output: str
    exit_code: int
    signal: Optional[str] = None
    gdb_available: bool = True
    stdout: str = ""
    stderr: str = ""


def gdb_argv(cmd: List[str]) -> List[str]:
    return [
        "gdb",
        "-q",
        "-batch",
        # -iex runs before the binary loads; a plain -ex is too late to stop
        # the debuginfod prompt (and its network lookups).
        "-iex",
        "set debuginfod enabled off",
        "-ex",
        "set pagination off",
        "-ex",
        "set confirm off",
        "-ex",
        "handle SIGABRT stop print nopass",
        "-ex",
        "handle SIGSEGV stop print nopass",
        "-ex",
        "run",
        "-ex",
        f"echo \\n{SIGNAL_THREAD_MARK}\\n",
        "-ex",
        "bt",
        "-ex",
        f"echo \\n{ALL_THREADS_MARK}\\n",
        "-ex",
        "thread apply all bt",
        "-ex",
        "quit",
        "--args",
        *cmd,
    ]


def parse_inferior_status(output: str) -> Tuple[Optional[int], Optional[str]]:
    """(exit_code, signal_name) of the inferior, from gdb's output.

    A signal maps to -signum, the subprocess convention the plain repro
    path reports. (None, None) when gdb never got the program running.
    """
    match = _SIGNAL_RE.search(output)
    if match:
        name = match.group(1)
        try:
            return -signal.Signals[name].value, name
        except KeyError:
            return 1, name
    match = _EXIT_CODE_RE.search(output)
    if match:
        return int(match.group(1), 8), None
    if _EXIT_OK_RE.search(output):
        return 0, None
    return None, None


def signal_frames(output: str, limit: int = 12) -> List[str]:
    """Frames of the thread that took the signal, innermost first."""
    if not _SIGNAL_RE.search(output) or SIGNAL_THREAD_MARK not in output:
        return []
    block = output.split(SIGNAL_THREAD_MARK, 1)[1].split(ALL_THREADS_MARK, 1)[0]
    frames = [line.strip() for line in block.splitlines() if _FRAME_RE.match(line.strip())]
    return frames[:limit]


def run_under_gdb(cmd: List[str], env: Dict[str, str], cwd: Optional[str] = None) -> GdbRun:
    if shutil.which("gdb") is None:
        proc = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, text=True)
        return GdbRun(
            output="(gdb not installed; ran without a backtrace)\n",
            exit_code=proc.returncode,
            gdb_available=False,
            stdout=proc.stdout,
            stderr=proc.stderr,
        )
    result = subprocess.run(
        gdb_argv(cmd), env=env, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    output = result.stdout
    exit_code, sig = parse_inferior_status(output)
    if exit_code is None:
        # gdb could not start the program; never report that as a clean run.
        exit_code = result.returncode or 1
    return GdbRun(output=output, exit_code=exit_code, signal=sig)


__all__ = [
    "ALL_THREADS_MARK",
    "GdbRun",
    "SIGNAL_THREAD_MARK",
    "gdb_argv",
    "parse_inferior_status",
    "run_under_gdb",
    "signal_frames",
]
