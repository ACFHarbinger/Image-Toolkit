"""Tests for D5 bundle/replay (#391).

Covers build_bundle (D20 redaction: captures only with the flag, zip and
folder modes), replay_bundle (re-runs the captured command under
telemetry, writes a new investigation), and the CLI wiring (bundle verb +
repro --from-bundle).
"""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest
from tool.host.bundle import build_bundle, replay_bundle
from tool.host.store import WorkspaceStore
from tool.model.session import TELEMETRY_DIR  # noqa: F401  (ensure model import)

_GIT = {"commit": "0123456789abcdef", "branch": "main", "dirty": False, "dirty_hash": None}


@pytest.fixture
def store(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    return WorkspaceStore(root=root)


@pytest.fixture
def investigation(store, tmp_path):
    """An investigation with notes, one linked session, and a run sidecar
    carrying the captured command (the D1 run record contract)."""
    inv = store.create_investigation("demo")
    inv.append_note("first observation", author="test")
    inv.append_note("second observation", author="test")

    tel = tmp_path / "telemetry"
    tel.mkdir()
    session_path = tel / "telemetry-4242.jsonl"
    session_path.write_text(json.dumps({"t": 0.0, "category": "a", "event": "e"}) + "\n", encoding="utf-8")
    inv.link_session(str(session_path))

    # D1 run sidecar: <session>.run.json with command/cwd/exit.
    sidecar = session_path.with_suffix(session_path.suffix + ".run.json")
    sidecar.write_text(
        json.dumps(
            {
                "run": {
                    "verb": "test",
                    "command": [sys.executable, "-c", "print('replayed-ok')"],
                    "cwd": str(tmp_path),
                    "exit_code": 0,
                    "env": {"QT_QPA_PLATFORM": "offscreen"},
                    "git": _GIT,
                }
            }
        ),
        encoding="utf-8",
    )
    # A crash capture: D20 keeps it local unless --include-captures.
    (inv.root / "gdb-backtrace.txt").write_text("Program received signal SIGABRT\n#0 abort ()\n", encoding="utf-8")
    return inv


class TestBuildBundle:
    def test_zip_excludes_captures_by_default(self, store, investigation, tmp_path):
        result = build_bundle(store, "demo", dest_dir=tmp_path, zip_out=True)
        assert result.path == tmp_path / "demo.zip"
        assert result.path.exists()
        with zipfile.ZipFile(result.path) as zf:
            names = set(zf.namelist())
        assert "demo/manifest.json" in names
        assert "demo/notes.jsonl" in names
        assert "demo/repro.sh" in names
        assert not any("captures/" in n for n in names), "D20: captures must stay local by default"
        assert not any("gdb-backtrace" in n for n in names), "D20: crash captures stay local by default"
        # repro.sh should re-run the captured command
        with zipfile.ZipFile(result.path) as zf:
            script = zf.read("demo/repro.sh").decode()
        assert "exec " + sys.executable in script
        assert "replayed-ok" in script

    def test_include_captures_adds_telemetry_and_sidecar(self, store, investigation, tmp_path):
        result = build_bundle(store, "demo", dest_dir=tmp_path, zip_out=True, include_captures=True)
        assert result.n_captures == 3  # telemetry jsonl + run sidecar + gdb backtrace
        with zipfile.ZipFile(result.path) as zf:
            names = set(zf.namelist())
        assert "demo/captures/telemetry-4242.jsonl" in names
        assert "demo/captures/telemetry-4242.jsonl.run.json" in names
        assert "demo/captures/gdb-backtrace.txt" in names
        assert "demo/gdb-backtrace.txt" not in names

    def test_default_bundle_carries_code_version_and_config(self, store, investigation, tmp_path):
        assert investigation.git is None  # only the run sidecar knows the commit
        result = build_bundle(store, "demo", dest_dir=tmp_path, zip_out=False)
        assert result.git == _GIT
        manifest = json.loads((result.path / "manifest.json").read_text())
        assert manifest["git"] == _GIT
        run = json.loads((result.path / "run.json").read_text())
        assert run["code_version"] == _GIT
        assert run["config"]["command"][1:] == ["-c", "print('replayed-ok')"]
        assert run["config"]["env"] == {"QT_QPA_PLATFORM": "offscreen"}
        assert run["config"]["exit_code"] == 0

    def test_runner_channels_reach_run_config_but_samples_stay_local(self, store, tmp_path):
        # D1 sidecars carry channels + process cmdlines; only the former is config.
        from tool.host.runner import resolve_channels, run_workflow

        tel = tmp_path / "tel"
        tel.mkdir()
        target = tel / "telemetry-77.jsonl"
        code = f"import pathlib; pathlib.Path({str(target)!r}).write_text('{{}}')"
        record = run_workflow(
            "test",
            [sys.executable, "-c", code],
            cwd=tmp_path,
            telemetry_dir=tel,
            channels=resolve_channels(None, ["git=off"]),
            sample_interval=0.1,
            vram_probe=None,
        )
        inv = store.create_investigation("chan")
        inv.link_session(record.session_path)
        result = build_bundle(store, "chan", dest_dir=tmp_path, zip_out=False)
        config = json.loads((result.path / "run.json").read_text())["config"]
        assert config["channels"]["runner.git"] is False
        assert config["channels"]["runner.system"] is True
        assert "process_tree" not in config and "system" not in config

    def test_folder_mode_no_zip(self, store, investigation, tmp_path):
        result = build_bundle(store, "demo", dest_dir=tmp_path, zip_out=False)
        assert result.path == tmp_path / "demo"
        assert (result.path / "manifest.json").exists()
        assert (result.path / "notes.jsonl").exists()
        assert (result.path / "repro.sh").exists()
        manifest = json.loads((result.path / "manifest.json").read_text())
        assert manifest["name"] == "demo"
        assert manifest["sessions"]  # linked session recorded

    def test_no_command_bundle_omits_repro_script(self, store, tmp_path):
        inv = store.create_investigation("norepro")
        inv.append_note("just notes", author="test")
        result = build_bundle(store, "norepro", dest_dir=tmp_path, zip_out=False)
        assert not (result.path / "repro.sh").exists()

    def test_captures_include_in_root_run_sidecar(self, store, tmp_path):
        # cmd_repro writes repro.run.json inside the investigation when no
        # telemetry session was produced; --include-captures must carry it.
        inv = store.create_investigation("rootside")
        inv.append_note("note", author="test")
        sidecar = inv.root / "repro.run.json"
        sidecar.write_text(
            json.dumps({"run": {"command": ["echo", "hi"], "cwd": str(tmp_path)}}),
            encoding="utf-8",
        )
        result = build_bundle(store, "rootside", dest_dir=tmp_path, zip_out=True, include_captures=True)
        assert result.n_captures == 1
        with zipfile.ZipFile(result.path) as zf:
            names = set(zf.namelist())
        assert "rootside/captures/repro.run.json" in names
        # repro.sh is derived from that sidecar
        with zipfile.ZipFile(result.path) as zf:
            script = zf.read("rootside/repro.sh").decode()
        assert "exec echo hi" in script


class TestRedaction:
    def _home_run(self, store, tmp_path, monkeypatch):
        home = tmp_path / "home"
        monkeypatch.setenv("HOME", str(home))
        inv = store.create_investigation("homey")
        (inv.root / "repro.run.json").write_text(
            json.dumps(
                {
                    "run": {
                        "command": [str(home / "venv/bin/python"), "-c", "pass"],
                        "cwd": str(home / "repo"),
                        "env": {"HOME": str(home), "PATH": f"{home}/venv/bin:/usr/bin"},
                    }
                }
            ),
            encoding="utf-8",
        )
        return home

    def test_run_config_redacts_home_by_default(self, store, tmp_path, monkeypatch):
        home = self._home_run(store, tmp_path, monkeypatch)
        result = build_bundle(store, "homey", dest_dir=tmp_path / "out", zip_out=False)
        run = json.loads((result.path / "run.json").read_text())
        assert run["config"]["cwd"] == "~/repo"
        assert run["config"]["command"][0] == "~/venv/bin/python"
        assert run["config"]["env"] == {"HOME": "~", "PATH": "~/venv/bin:/usr/bin"}
        assert str(home) not in (result.path / "run.json").read_text()
        # repro.sh keeps the real path so replay still runs it.
        assert str(home / "repo") in (result.path / "repro.sh").read_text()

    def test_manifest_and_notes_are_redacted_and_gdb_notes_stay_local(self, store, tmp_path, monkeypatch):
        from tool.host.bundle import GDB_NOTE_AUTHOR

        home = self._home_run(store, tmp_path, monkeypatch)
        inv = store.open_investigation("homey")
        session = home / ".image-toolkit" / "telemetry" / "telemetry-1.jsonl"
        session.parent.mkdir(parents=True)
        session.write_text("{}\n", encoding="utf-8")
        inv.link_session(str(session))
        inv.append_note(f"session: {session}", author="tool.repro")
        inv.append_note("gdb top frame: #0 abort () at /usr/lib/x.c:1", author=GDB_NOTE_AUTHOR)

        result = build_bundle(store, "homey", dest_dir=tmp_path / "out", zip_out=False)
        for name in ("manifest.json", "notes.jsonl"):
            assert str(home) not in (result.path / name).read_text(), name
        notes = [json.loads(line) for line in (result.path / "notes.jsonl").read_text().splitlines()]
        assert "session: ~/.image-toolkit/telemetry/telemetry-1.jsonl" in [n["text"] for n in notes]
        assert all(n["author"] != GDB_NOTE_AUTHOR for n in notes)

        result = build_bundle(store, "homey", dest_dir=tmp_path / "out", zip_out=False, include_captures=True)
        notes = (result.path / "notes.jsonl").read_text()
        assert "gdb top frame" in notes and str(home) not in notes

    def test_redaction_follows_the_workspace_setting(self, store, tmp_path, monkeypatch):
        from tool.host.settings import Settings

        home = self._home_run(store, tmp_path, monkeypatch)
        store.save_settings(Settings(redact_home_paths=False))
        result = build_bundle(store, "homey", dest_dir=tmp_path / "out", zip_out=False)
        run = json.loads((result.path / "run.json").read_text())
        assert run["config"]["cwd"] == str(home / "repo")


class TestReproRoundTrip:
    def test_repro_investigation_bundles_with_code_version(self, tmp_path, capsys):
        from tool.devtool import main as cli_main

        ws, tel, out = tmp_path / "ws", tmp_path / "tel", tmp_path / "out"
        tel.mkdir()
        base = ["--workspace", str(ws), "--telemetry-dir", str(tel)]
        assert cli_main([*base, "repro", "--scenario", "rt", "--", sys.executable, "-c", "pass"]) == 0
        assert cli_main([*base, "bundle", "rt", "--out", str(out), "--no-zip"]) == 0
        assert "code version:" in capsys.readouterr().out
        manifest = json.loads((out / "rt" / "manifest.json").read_text())
        assert manifest["git"] is not None and "commit" in manifest["git"]
        run = json.loads((out / "rt" / "run.json").read_text())
        assert run["config"]["verb"] == "repro"
        assert run["code_version"] == manifest["git"]


class TestReplayBundle:
    def test_replays_command_and_writes_investigation(self, store, investigation, tmp_path):
        bundle = build_bundle(store, "demo", dest_dir=tmp_path, zip_out=True)
        result = replay_bundle(bundle.path, store, telemetry_dir=tmp_path / "telemetry")
        assert result["exit_code"] == 0
        assert result["investigation"].startswith("replay-demo-")
        assert "replayed-ok" in " ".join(result["command"])
        root = Path(result["root"])
        assert (root / "notes.jsonl").exists()
        notes = (root / "notes.jsonl").read_text()
        assert "replayed from bundle" in notes
        assert "exit=0" in notes

    def test_replays_from_folder_artifact(self, store, investigation, tmp_path):
        bundle = build_bundle(store, "demo", dest_dir=tmp_path, zip_out=False)
        result = replay_bundle(bundle.path, store, telemetry_dir=tmp_path / "telemetry")
        assert result["exit_code"] == 0
        assert result["investigation"].startswith("replay-demo-")

    def test_rejects_non_bundle_artifact(self, store, tmp_path):
        junk = tmp_path / "junk.zip"
        with zipfile.ZipFile(junk, "w") as zf:
            zf.writestr("readme.txt", "not a bundle")
        with pytest.raises(ValueError):
            replay_bundle(junk, store)


class TestCliWiring:
    def test_parser_exposes_bundle_verb(self):
        from tool.cli.parser import build_parser

        parser = build_parser()
        args = parser.parse_args(["bundle", "demo", "--include-captures", "--out", "/tmp/x"])
        assert args.command == "bundle"
        assert args.investigation == "demo"
        assert args.include_captures is True
        assert args.out == "/tmp/x"

    def test_repro_accepts_from_bundle(self):
        from tool.cli.parser import build_parser

        parser = build_parser()
        args = parser.parse_args(["repro", "--from-bundle", "demo.zip"])
        assert args.command == "repro"
        assert args.from_bundle == "demo.zip"

    def test_commands_table_registers_bundle(self):
        from tool.cli.parser import COMMANDS

        assert "bundle" in COMMANDS
        assert callable(COMMANDS["bundle"])
