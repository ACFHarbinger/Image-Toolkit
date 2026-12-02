"""D1 runner integration: launch a named workflow under telemetry.

Each explicit verb (build/test/app/bench/repro) runs a fixed command with
IMAGE_TOOLKIT_TELEMETRY=1 and records a Session manifest carrying the
command, cwd, env snapshot, and exit status -- so a crash/hang/failure is
attributable to a specific command + environment, not an orphan JSONL.

No arbitrary shell execution (D27): only the named workflows wired here.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

from ..model import list_sessions
from .git import git_state
from .plugins import Channel
from .settings import Settings

# D28 capture channels. Settings.channel_enabled is one flat dict shared with
# every plugin (telemetry_workbench already owns "telemetry"), hence the prefix.
RUNNER_CHANNELS = (
    Channel("runner.command_env", "Allowlisted environment snapshot"),
    Channel("runner.git", "Git commit, branch and dirty hash"),
    Channel("runner.stdout_stderr", "Captured stdout/stderr"),
    Channel("runner.telemetry", "IMAGE_TOOLKIT_TELEMETRY=1 session JSONL"),
    Channel("runner.system", "RSS/CPU samples of the process tree, VRAM via nvidia-smi"),
    Channel("runner.process_tree", "Processes seen under the child, kept for a hang"),
    Channel("runner.screenshots", "Screen captures (deferred in v1)", default_enabled=False),
)
CHANNEL_KEYS = tuple(c.key for c in RUNNER_CHANNELS)
SCREENSHOTS_DEFERRED = "screenshots are not captured in v1 (deferred)"


def _channel_key(name: str) -> str:
    key = name if name.startswith("runner.") else f"runner.{name}"
    if key not in CHANNEL_KEYS:
        short = ", ".join(k.split(".", 1)[1] for k in CHANNEL_KEYS)
        raise ValueError(f"unknown capture channel {name!r} (known: {short})")
    return key


def resolve_channels(
    settings: Optional[Settings] = None,
    overrides: Iterable[str] = (),
) -> Dict[str, bool]:
    """Channel key -> enabled: plugin defaults, then settings, then overrides.

    Overrides are ``name=on|off`` tokens (``system=off``), comma-separable;
    the ``runner.`` prefix is optional.
    """
    settings = settings or Settings()
    resolved = {c.key: settings.is_channel_enabled(c.key, c.default_enabled) for c in RUNNER_CHANNELS}
    tokens = [t.strip() for raw in overrides for t in raw.split(",") if t.strip()]
    for token in tokens:
        name, sep, value = token.partition("=")
        value = value.strip().lower()
        if not sep or value not in ("on", "off"):
            raise ValueError(f"channel override must be NAME=on|off, got {token!r}")
        resolved[_channel_key(name.strip())] = value == "on"
    return resolved


# Env keys worth recording in a manifest (no secrets, no large blobs).
_ENV_ALLOWLIST = (
    "HOME",
    "PATH",
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XDG_SESSION_TYPE",
    "QT_QPA_PLATFORM",
    "QT_FFMPEG_DECODING_HW_DEVICE_TYPES",
    "PYTHONPATH",
    "VIRTUAL_ENV",
)


def env_snapshot(env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Curated subset of the environment (allowlist only)."""
    src = env if env is not None else os.environ
    return {key: src[key] for key in _ENV_ALLOWLIST if key in src}


# run.json keeps only the tail of captured output: a full pytest log would
# bloat every sidecar, and the failure summary is at the end.
OUTPUT_TAIL_CHARS = 64 * 1024


@dataclass
class RunRecord:
    """One attributable workflow run."""

    verb: str
    command: List[str]
    cwd: str
    exit_code: int
    started_at: float
    ended_at: float
    env: Dict[str, str] = field(default_factory=dict)
    git: Dict[str, Any] = field(default_factory=dict)
    session_path: Optional[str] = None
    manifest_path: Optional[str] = None
    stdout: str = ""
    stderr: str = ""
    channels: Dict[str, bool] = field(default_factory=dict)
    timed_out: bool = False
    system: Optional[Dict[str, Any]] = None
    process_tree: Optional[List[Dict[str, Any]]] = None
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        data = {
            "format": "tool.run",
            "version": 1,
            "verb": self.verb,
            "command": self.command,
            "cwd": self.cwd,
            "exit_code": self.exit_code,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_s": round(self.ended_at - self.started_at, 3),
            "env": self.env,
            "git": self.git,
            "session": self.session_path,
        }
        # Disabled channels are omitted, not recorded empty.
        if not self.channels:
            return data
        if not self.channels.get("runner.command_env", True):
            data.pop("env")
        if not self.channels.get("runner.git", True):
            data.pop("git")
        data["channels"] = dict(self.channels)
        data["timed_out"] = self.timed_out
        if self.system is not None:
            data["system"] = self.system
        if self.process_tree is not None:
            data["process_tree"] = self.process_tree
        if self.channels.get("runner.stdout_stderr", True):
            for key, text in (("stdout", self.stdout), ("stderr", self.stderr)):
                if text:
                    data[key] = text[-OUTPUT_TAIL_CHARS:]
                    if len(text) > OUTPUT_TAIL_CHARS:
                        data[key + "_truncated"] = True
        if self.notes:
            data["notes"] = list(self.notes)
        return data


def _newest_session(after: float, directory: Optional[Path] = None) -> Optional[Path]:
    """Newest telemetry JSONL modified at/after *after* (the run's session)."""
    sessions = [s for s in list_sessions(directory) if s.stat().st_mtime >= after]
    return max(sessions, key=lambda p: p.stat().st_mtime) if sessions else None


def _nvidia_vram_by_pid() -> Optional[Dict[int, float]]:
    """pid -> used GPU memory (MiB), or None when nvidia-smi is unavailable."""
    exe = shutil.which("nvidia-smi")
    if exe is None:
        return None
    try:
        out = subprocess.run(
            [exe, "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    usage: Dict[int, float] = {}
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == 2 and parts[0].isdigit():
            try:
                usage[int(parts[0])] = usage.get(int(parts[0]), 0.0) + float(parts[1])
            except ValueError:
                continue
    return usage


class _ProcessMonitor:
    """Polls the child's process tree for the system and process_tree channels.

    The tree is gone by the time the child exits, so it is recorded while
    alive: every process seen, plus the live tree at the last poll.
    """

    def __init__(
        self,
        pid: int,
        *,
        interval: float,
        system: bool,
        process_tree: bool,
        vram_probe: Optional[Callable[[], Optional[Dict[int, float]]]],
    ) -> None:
        import psutil

        self._psutil = psutil
        self.pid = pid
        self.interval = interval
        self.system = system
        self.process_tree = process_tree
        self.vram_probe = vram_probe
        self.samples: List[Dict[str, Any]] = []
        self.seen: Dict[int, Dict[str, Any]] = {}
        self.vram_available: Optional[bool] = None
        self._procs: Dict[int, Any] = {}
        self._t0 = time.time()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="devtool-run-monitor", daemon=True)

    def start(self) -> None:
        self.poll()  # a sample even for a child that exits within one interval
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=max(1.0, self.interval * 4))

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self.poll()

    def _tree(self) -> List[Any]:
        psutil = self._psutil
        try:
            root = self._procs.get(self.pid) or psutil.Process(self.pid)
            procs = [root, *root.children(recursive=True)]
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return []
        # Reuse Process objects so cpu_percent() measures since the last poll.
        out = []
        for proc in procs:
            out.append(self._procs.setdefault(proc.pid, proc))
        return out

    def poll(self) -> None:
        psutil = self._psutil
        rss = 0
        cpu = 0.0
        pids: List[int] = []
        now = round(time.time() - self._t0, 3)
        for proc in self._tree():
            try:
                with proc.oneshot():
                    rss += proc.memory_info().rss
                    cpu += proc.cpu_percent(interval=None)
                    if self.process_tree:
                        entry = self.seen.get(proc.pid)
                        if entry is None:
                            entry = self.seen[proc.pid] = {
                                "pid": proc.pid,
                                "ppid": proc.ppid(),
                                "name": proc.name(),
                                "cmdline": " ".join(proc.cmdline())[:300],
                                "first_seen_s": now,
                            }
                        entry["last_seen_s"] = now
                pids.append(proc.pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        if not pids or not self.system:
            return
        sample: Dict[str, Any] = {
            "t": now,
            "rss_mb": round(rss / 1048576, 2),
            "cpu_percent": round(cpu, 1),
            "procs": len(pids),
        }
        if self.vram_probe is not None and self.vram_available is not False:
            usage = self.vram_probe()
            self.vram_available = usage is not None
            if usage is not None:
                sample["vram_mb"] = round(sum(usage.get(pid, 0.0) for pid in pids), 1)
        self.samples.append(sample)

    def live_pids(self) -> List[int]:
        return [proc.pid for proc in self._tree()]

    def system_summary(self) -> Dict[str, Any]:
        summary: Dict[str, Any] = {
            "interval_s": self.interval,
            "samples": self.samples,
            "peak_rss_mb": max((s["rss_mb"] for s in self.samples), default=None),
        }
        vram = [s["vram_mb"] for s in self.samples if "vram_mb" in s]
        summary["peak_vram_mb"] = max(vram) if vram else None
        if not self.vram_available:
            summary["vram"] = "unavailable (no nvidia-smi)" if self.vram_probe else "not polled"
        return summary

    def tree_snapshot(self) -> List[Dict[str, Any]]:
        return sorted(self.seen.values(), key=lambda e: e["first_seen_s"])


def _kill_tree(pid: int) -> None:
    import psutil

    try:
        root = psutil.Process(pid)
        procs = [*root.children(recursive=True), root]
    except psutil.NoSuchProcess:
        return
    for proc in procs:
        try:
            proc.kill()
        except psutil.NoSuchProcess:
            continue
    psutil.wait_procs(procs, timeout=5)


def run_workflow(
    verb: str,
    command: List[str],
    *,
    cwd: Optional[Path] = None,
    env_extra: Optional[Dict[str, str]] = None,
    telemetry_dir: Optional[Path] = None,
    capture_output: bool = True,
    check: bool = False,
    channels: Optional[Dict[str, bool]] = None,
    timeout: Optional[float] = None,
    sample_interval: float = 1.0,
    vram_probe: Optional[Callable[[], Optional[Dict[int, float]]]] = _nvidia_vram_by_pid,
) -> RunRecord:
    """Run *command* under telemetry and record an attributable RunRecord.

    *channels* (see resolve_channels) selects what is captured; None means
    the channel defaults. Output is captured only when both *capture_output*
    and the stdout_stderr channel are on; otherwise it goes to the terminal.
    On *timeout* the process tree is snapshotted, then killed (a hang).
    Writes a <session>.run.json sidecar when the run produced a session.
    """
    channels = dict(channels) if channels is not None else resolve_channels()
    on = channels.get
    cwd = Path(cwd) if cwd is not None else Path.cwd()
    env = os.environ.copy()
    if on("runner.telemetry", True):
        env["IMAGE_TOOLKIT_TELEMETRY"] = "1"
    else:
        env.pop("IMAGE_TOOLKIT_TELEMETRY", None)
    if env_extra:
        env.update(env_extra)

    notes: List[str] = []
    if on("runner.screenshots", False):
        notes.append(SCREENSHOTS_DEFERRED)
    want_system = on("runner.system", True)
    want_tree = on("runner.process_tree", True)
    if want_system or want_tree:
        try:
            import psutil  # noqa: F401
        except ImportError:
            notes.append("system/process_tree not captured: psutil is not installed")
            want_system = want_tree = False

    capture = capture_output and on("runner.stdout_stderr", True)
    pipe = subprocess.PIPE if capture else None
    started = time.time()
    proc = subprocess.Popen(command, cwd=str(cwd), env=env, stdout=pipe, stderr=pipe, text=capture)
    monitor = None
    if want_system or want_tree:
        monitor = _ProcessMonitor(
            proc.pid,
            interval=sample_interval,
            system=want_system,
            process_tree=want_tree,
            vram_probe=vram_probe,
        )
        monitor.start()
    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        if monitor is not None:
            monitor.stop()
            monitor.poll()  # the hung tree, before it is killed
        _kill_tree(proc.pid)
        stdout, stderr = proc.communicate()
    finally:
        if monitor is not None:
            monitor.stop()
    ended = time.time()
    if check and proc.returncode != 0 and not timed_out:
        raise subprocess.CalledProcessError(proc.returncode, command, stdout, stderr)

    session_path = _newest_session(started, directory=telemetry_dir) if on("runner.telemetry", True) else None
    record = RunRecord(
        verb=verb,
        command=list(command),
        cwd=str(cwd),
        exit_code=proc.returncode,
        started_at=started,
        ended_at=ended,
        env=env_snapshot(env) if on("runner.command_env", True) else {},
        git=git_state(cwd) if on("runner.git", True) else {},
        session_path=str(session_path) if session_path else None,
        stdout=stdout or "",
        stderr=stderr or "",
        channels=channels,
        timed_out=timed_out,
        system=monitor.system_summary() if monitor is not None and want_system else None,
        process_tree=monitor.tree_snapshot() if monitor is not None and want_tree else None,
        notes=notes,
    )

    if session_path is not None:
        record.manifest_path = str(_write_run_manifest(session_path, record))
    return record


def _write_run_manifest(session_path: Path, record: RunRecord) -> Path:
    dest = session_path.with_suffix(session_path.suffix + ".run.json")
    payload = {
        "format": "tool.session",
        "version": 1,
        "session": str(session_path),
        "run": record.to_dict(),
    }
    dest.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return dest


__all__ = [
    "CHANNEL_KEYS",
    "RUNNER_CHANNELS",
    "RunRecord",
    "env_snapshot",
    "resolve_channels",
    "run_workflow",
]
