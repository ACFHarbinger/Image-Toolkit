import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from tool.debug import Session
from tool.devtool import main as cli_main
from tool.host import gdbwrap
from tool.host.scenarios import REPO_ROOT, get_scenario, list_scenarios
from tool.model import Investigation
from tool.queries.hypothesis import generate_hypothesis


def _ev(t, category, event, tid=1, tname="MainThread", **fields):
    base = {
        "t": t,
        "wall": 1786567965.0 + t,
        "pid": 999,
        "tid": tid,
        "tname": tname,
        "category": category,
        "event": event,
    }
    base.update(fields)
    return base


def _write_session(path: Path, events: list) -> Path:
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return path


def test_hypothesis_clean_run():
    hypo = generate_hypothesis(session=None, exit_code=0)
    assert "Clean execution" in hypo


def test_hypothesis_signal_and_orphans(tmp_path):
    events = [
        _ev(0.1, "downloader", "download_batch.start", tid=1),
        _ev(0.2, "scanner", "scan_dir.start", tid=2),
    ]
    path = _write_session(tmp_path / "telemetry-555.jsonl", events)
    session = Session.open(path)
    session.truncated_final_line = True

    hypo = generate_hypothesis(
        session=session,
        exit_code=134,
        gdb_trace="Thread 1 (Thread 0x7f): #0 0x1e74d5 in QObjectPrivate::ConnectionData::deleteOrphaned",
    )
    assert "SIGABRT" in hypo
    assert "died mid-telemetry write" in hypo
    assert "downloader" in hypo or "scanner" in hypo
    assert "deleteOrphaned" in hypo


def test_hypothesis_overlaps_and_socket_notifier(tmp_path):
    events = [
        _ev(0.1, "scanner", "scan_dir.start", img_thread=101),
        _ev(0.15, "scanner", "scan_dir.start", img_thread=102),
        _ev(0.2, "scanner", "scan_dir.end", img_thread=101),
        _ev(0.25, "scanner", "scan_dir.end", img_thread=102),
    ]
    path = _write_session(tmp_path / "telemetry-777.jsonl", events)
    session = Session.open(path)

    hypo = generate_hypothesis(
        session=session,
        exit_code=139,
        gdb_trace="QSocketNotifier: Socket notifiers cannot be enabled or disabled from another thread",
    )
    assert "SIGSEGV" in hypo
    assert "Thread collision detected" in hypo
    assert "socket notifier" in hypo.lower()


def test_scenario_catalog():
    scenarios = list_scenarios()
    assert len(scenarios) >= 4
    names = [s.name for s in scenarios]
    assert "media-loader-stress" in names
    assert "telemetry-span-test" in names

    sc = get_scenario("media-loader-stress")
    assert sc is not None
    assert "downloader" in sc.tags
    assert len(sc.command) > 0


def test_cli_repro_list_scenarios(capsys):
    ret = cli_main(["repro", "--list-scenarios"])
    assert ret == 0
    out, err = capsys.readouterr()
    assert "Available Reproduction Scenarios:" in out
    assert "media-loader-stress" in out
    assert "telemetry-span-test" in out


# ---------------------------------------------------------------------------
# A4 crash capture: gdb status parsing, frames, end-to-end repro
# ---------------------------------------------------------------------------

_GDB_ABORT = "\n".join(
    [
        "Program received signal SIGABRT, Aborted.",
        "__pthread_kill_implementation (threadid=<optimized out>) at ./nptl/pthread_kill.c:44",
        "",
        gdbwrap.SIGNAL_THREAD_MARK,
        "#0  __pthread_kill_implementation () at ./nptl/pthread_kill.c:44",
        "#1  0x00007f in QObjectPrivate::ConnectionData::deleteOrphaned () from libQt6Core.so.6",
        "#2  0x00007f in main ()",
        "",
        gdbwrap.ALL_THREADS_MARK,
        'Thread 2 (Thread 0x7f (LWP 2) "worker"):',
        "#0  0x00007f in poll () from libc.so.6",
    ]
)


def test_hypothesis_gdb_signal_with_exit_zero_is_not_clean():
    # The old --gdb path passed exit 0; a caught signal must still be reported.
    hypo = generate_hypothesis(None, 0, _GDB_ABORT)
    assert "Clean execution" not in hypo
    assert "SIGABRT" in hypo
    assert "deleteOrphaned" in hypo


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("[Inferior 1 (process 7) exited normally]", (0, None)),
        ("[Inferior 1 (process 7) exited with code 012]", (10, None)),
        (_GDB_ABORT, (-6, "SIGABRT")),
        ("Program terminated with signal SIGSEGV, Segmentation fault.", (-11, "SIGSEGV")),
        ("No executable file specified.", (None, None)),
    ],
)
def test_parse_inferior_status(output, expected):
    assert gdbwrap.parse_inferior_status(output) == expected


def test_signal_frames_reads_only_the_signal_thread():
    frames = gdbwrap.signal_frames(_GDB_ABORT)
    assert [f.split()[0] for f in frames] == ["#0", "#1", "#2"]
    assert not any("poll" in f for f in frames)
    assert gdbwrap.signal_frames(_GDB_ABORT, limit=1) == [frames[0]]
    assert gdbwrap.signal_frames("[Inferior 1 (process 7) exited normally]") == []


def test_run_under_gdb_without_gdb_still_runs_and_keeps_exit(monkeypatch):
    monkeypatch.setattr(gdbwrap.shutil, "which", lambda _name: None)
    run = gdbwrap.run_under_gdb([sys.executable, "-c", "import sys; sys.exit(4)"], env=dict(os.environ))
    assert run.gdb_available is False
    assert run.exit_code == 4


def test_scenario_paths_exist():
    for sc in list_scenarios():
        paths = [a for a in sc.command[1:] if a.endswith(".py")]
        assert paths, sc.name
        for rel in paths:
            assert (REPO_ROOT / rel).is_file(), f"{sc.name}: {rel} is missing"


def _repro_args(tmp_path, *extra):
    ws, tel = tmp_path / "ws", tmp_path / "tel"
    tel.mkdir(exist_ok=True)
    return ws, tel, ["--workspace", str(ws), "--telemetry-dir", str(tel), "repro", *extra]


def _telemetry_writer(tel: Path, tail: str) -> str:
    """Child code writing one orphaned scanner span to tel, then running *tail*."""
    line = json.dumps({"t": 0.1, "category": "scanner", "event": "scan_dir.start", "tid": 1, "tname": "Main"})
    return (
        "import os, pathlib\n"
        f"pathlib.Path({str(tel)!r}, f'telemetry-{{os.getpid()}}.jsonl').write_text({line!r} + '\\n')\n" + tail
    )


def test_cli_repro_runs_command_end_to_end(tmp_path, capsys):
    ws, tel, argv = _repro_args(tmp_path, "--scenario", "e2e", "--tui")
    code = _telemetry_writer(tel, "import sys; sys.exit(3)")
    assert cli_main([*argv, "--", sys.executable, "-c", code]) == 0
    out = capsys.readouterr().out
    assert "repro exit=3" in out
    assert "orphaned_spans=1" in out
    assert "Crash Forensics Splicer" in out  # --tui rendered the crash view

    inv = Investigation.open(ws / "e2e")
    assert len(inv.sessions) == 1
    session = Path(inv.sessions[0])
    assert session.parent == tel
    run = json.loads(session.with_suffix(".jsonl.run.json").read_text())["run"]
    assert run["exit_code"] == 3
    assert run["command"][0] == sys.executable
    assert inv.git is not None and "commit" in inv.git
    assert any("repro exit=3" in n["text"] for n in inv.notes())
    assert all(n["text"].strip() for n in inv.notes())


def test_cli_repro_tui_without_session_says_so(tmp_path, capsys):
    _ws, _tel, argv = _repro_args(tmp_path, "--scenario", "nosession", "--tui")
    assert cli_main([*argv, "--", sys.executable, "-c", "pass"]) == 0
    assert "no telemetry session to open in the crash view" in capsys.readouterr().err


@pytest.mark.skipif(shutil.which("gdb") is None, reason="gdb not installed")
def test_cli_repro_gdb_captures_signal_frames(tmp_path, capsys):
    ws, _tel, argv = _repro_args(tmp_path, "--scenario", "abort", "--gdb")
    assert cli_main([*argv, "--", sys.executable, "-c", "import os; os.abort()"]) == 0
    out = capsys.readouterr().out
    assert "repro exit=-6" in out
    assert "gdb: caught SIGABRT" in out
    assert "gdb frames (signal thread):" in out
    assert "#1 " in out
    assert "Clean execution" not in out
    assert "SIGABRT" in out.split("Hypothesis & Diagnosis:")[1]

    inv_root = ws / "abort"
    assert "Program received signal SIGABRT" in (inv_root / "gdb-backtrace.txt").read_text()
    run = json.loads((inv_root / "repro.run.json").read_text())["run"]
    assert run["exit_code"] == -6
    notes = " ".join(n["text"] for n in Investigation.open(inv_root).notes())
    assert "#0 " in notes and "#1 " not in notes
    from tool.host.bundle import GDB_NOTE_AUTHOR

    frame_notes = [n for n in Investigation.open(inv_root).notes() if "#0 " in n["text"]]
    assert frame_notes and all(n["author"] == GDB_NOTE_AUTHOR for n in frame_notes)
