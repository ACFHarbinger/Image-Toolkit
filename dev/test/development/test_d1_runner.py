"""Tests for D1 runner integration (build/test/app verbs open an
attributable Session: command, cwd, env snapshot, exit status)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from tool.host.runner import RunRecord, env_snapshot, run_workflow


@pytest.fixture(autouse=True)
def _no_nvidia_smi(monkeypatch):
    """Default channels poll nvidia-smi; keep tests off the driver."""
    import shutil

    from tool.host import runner

    real = shutil.which
    monkeypatch.setattr(
        runner.shutil, "which", lambda name, *a, **k: None if name == "nvidia-smi" else real(name, *a, **k)
    )


class TestEnvSnapshot:
    def test_allowlist_only(self):
        snap = env_snapshot({"HOME": "/home/x", "SECRET_TOKEN": "hunter2", "PATH": "/usr/bin"})
        assert "HOME" in snap
        assert "PATH" in snap
        assert "SECRET_TOKEN" not in snap


class TestRunWorkflow:
    def test_success_records_attribution(self, tmp_path):
        record = run_workflow(
            "test",
            [sys.executable, "-c", "print('ok')"],
            cwd=tmp_path,
        )
        assert isinstance(record, RunRecord)
        assert record.verb == "test"
        assert record.command == [sys.executable, "-c", "print('ok')"]
        assert record.cwd == str(tmp_path)
        assert record.exit_code == 0
        assert "ok" in record.stdout
        assert "git" in record.to_dict()

    def test_failure_captures_exit_code(self, tmp_path):
        record = run_workflow(
            "build",
            [sys.executable, "-c", "import sys; sys.exit(3)"],
            cwd=tmp_path,
        )
        assert record.exit_code == 3

    def test_telemetry_producing_run_writes_manifest(self, tmp_path):
        tel = tmp_path / "telemetry"
        tel.mkdir()
        target = tel / "telemetry-999.jsonl"
        line = json.dumps({"t": 0.0, "category": "a", "event": "e", "tid": 1})
        code = f"import pathlib; pathlib.Path({str(target)!r}).write_text({line!r})"
        record = run_workflow(
            "app",
            [sys.executable, "-c", code],
            cwd=tmp_path,
            telemetry_dir=tel,
        )
        assert record.exit_code == 0
        assert record.session_path is not None
        assert record.manifest_path is not None
        manifest = json.loads(Path(record.manifest_path).read_text())
        assert manifest["run"]["verb"] == "app"
        assert manifest["run"]["command"] == [sys.executable, "-c", code]


def _channels(**overrides):
    from tool.host.runner import resolve_channels

    return resolve_channels(None, [f"{k}={'on' if v else 'off'}" for k, v in overrides.items()])


_NO_VRAM = None  # vram_probe=None: never shell out to nvidia-smi in tests


class TestResolveChannels:
    def test_defaults_then_settings_then_overrides(self):
        from tool.host.runner import resolve_channels
        from tool.host.settings import Settings

        assert resolve_channels()["runner.system"] is True
        assert resolve_channels()["runner.screenshots"] is False
        settings = Settings(channel_enabled={"runner.system": False, "telemetry": False})
        resolved = resolve_channels(settings)
        assert resolved["runner.system"] is False
        # The telemetry_workbench plugin's "telemetry" key is a different channel.
        assert resolved["runner.telemetry"] is True
        assert resolve_channels(settings, ["system=on", "runner.git=off"])["runner.system"] is True
        assert resolve_channels(settings, ["git=off"])["runner.git"] is False

    def test_rejects_unknown_or_malformed(self):
        import pytest
        from tool.host.runner import resolve_channels

        with pytest.raises(ValueError, match="unknown capture channel"):
            resolve_channels(None, ["vram=on"])
        with pytest.raises(ValueError, match="NAME=on"):
            resolve_channels(None, ["system"])


class TestCaptureChannels:
    def test_disabled_channels_are_omitted(self, tmp_path, monkeypatch):
        monkeypatch.setenv("IMAGE_TOOLKIT_TELEMETRY", "1")
        tel = tmp_path / "telemetry"
        tel.mkdir()
        target = tel / "telemetry-1.jsonl"
        code = (
            "import os, pathlib; print(os.environ.get('IMAGE_TOOLKIT_TELEMETRY', 'unset')); "
            f"pathlib.Path({str(target)!r}).write_text('{{}}')"
        )
        channels = _channels(
            command_env=False, git=False, stdout_stderr=False, telemetry=False, system=False, process_tree=False
        )
        record = run_workflow(
            "test",
            [sys.executable, "-c", code],
            cwd=tmp_path,
            telemetry_dir=tel,
            channels=channels,
            vram_probe=_NO_VRAM,
        )
        data = record.to_dict()
        assert record.exit_code == 0
        assert record.stdout == "" and record.stderr == ""
        for key in ("env", "git", "system", "process_tree"):
            assert key not in data
        assert data["channels"]["runner.telemetry"] is False
        # Telemetry off: no session is claimed, no sidecar written.
        assert record.session_path is None and record.manifest_path is None
        assert not list(tel.glob("*.run.json"))

    def test_captured_output_reaches_the_record(self, tmp_path, monkeypatch):
        from tool.host import runner

        code = "import sys; print('out-line'); print('err-line', file=sys.stderr)"
        record = run_workflow(
            "test", [sys.executable, "-c", code], cwd=tmp_path, channels=_channels(), vram_probe=_NO_VRAM
        )
        data = record.to_dict()
        assert data["stdout"].strip() == "out-line" and data["stderr"].strip() == "err-line"
        assert "stdout_truncated" not in data

        monkeypatch.setattr(runner, "OUTPUT_TAIL_CHARS", 4)
        data = record.to_dict()
        assert data["stdout"] == "ine\n" and data["stdout_truncated"] is True

    def test_telemetry_off_unsets_inherited_flag(self, tmp_path, monkeypatch):
        monkeypatch.setenv("IMAGE_TOOLKIT_TELEMETRY", "1")
        code = "import os; print(os.environ.get('IMAGE_TOOLKIT_TELEMETRY', 'unset'))"
        off = run_workflow(
            "test", [sys.executable, "-c", code], cwd=tmp_path, channels=_channels(telemetry=False), vram_probe=_NO_VRAM
        )
        on = run_workflow("test", [sys.executable, "-c", code], cwd=tmp_path, channels=_channels(), vram_probe=_NO_VRAM)
        assert off.stdout.strip() == "unset"
        assert on.stdout.strip() == "1"

    def test_system_channel_samples_a_short_run(self, tmp_path):
        record = run_workflow(
            "test",
            [sys.executable, "-c", "import time; x = bytearray(20_000_000); time.sleep(0.6)"],
            cwd=tmp_path,
            channels=_channels(process_tree=False),
            sample_interval=0.1,
            vram_probe=_NO_VRAM,
        )
        system = record.to_dict()["system"]
        assert len(system["samples"]) >= 3
        assert all({"t", "rss_mb", "cpu_percent", "procs"} <= set(s) for s in system["samples"])
        assert system["peak_rss_mb"] >= 20
        assert system["vram"] == "not polled"
        assert "process_tree" not in record.to_dict()

    def test_system_channel_reports_vram_from_probe(self, tmp_path):
        import os

        record = run_workflow(
            "test",
            [sys.executable, "-c", "import time; time.sleep(0.4)"],
            cwd=tmp_path,
            channels=_channels(),
            sample_interval=0.1,
            vram_probe=lambda: {os.getpid(): 999.0},  # not the child: must not count
        )
        assert record.system["peak_vram_mb"] == 0.0
        missing = run_workflow(
            "test",
            [sys.executable, "-c", "pass"],
            cwd=tmp_path,
            channels=_channels(),
            sample_interval=0.1,
            vram_probe=lambda: None,
        )
        assert missing.system["vram"] == "unavailable (no nvidia-smi)"

    def test_timeout_snapshots_the_hung_tree_and_kills_it(self, tmp_path):
        import psutil

        code = (
            "import subprocess, sys, time; "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)"
        )
        record = run_workflow(
            "test",
            [sys.executable, "-c", code],
            cwd=tmp_path,
            channels=_channels(),
            timeout=1.5,
            sample_interval=0.1,
            vram_probe=_NO_VRAM,
        )
        assert record.timed_out is True
        tree = record.to_dict()["process_tree"]
        assert len(tree) >= 2
        root = tree[0]
        child = next(e for e in tree if e["ppid"] == root["pid"])
        assert "sleep(60)" in child["cmdline"]
        assert not psutil.pid_exists(child["pid"]) or psutil.Process(child["pid"]).status() == psutil.STATUS_ZOMBIE

    def test_screenshots_channel_is_reported_deferred(self, tmp_path):
        from tool.host.runner import SCREENSHOTS_DEFERRED

        record = run_workflow(
            "test",
            [sys.executable, "-c", "pass"],
            cwd=tmp_path,
            channels=_channels(screenshots=True, system=False, process_tree=False),
            vram_probe=_NO_VRAM,
        )
        assert record.to_dict()["notes"] == [SCREENSHOTS_DEFERRED]

    def test_sidecar_carries_channels(self, tmp_path):
        tel = tmp_path / "telemetry"
        tel.mkdir()
        target = tel / "telemetry-5.jsonl"
        record = run_workflow(
            "app",
            [sys.executable, "-c", f"import pathlib; pathlib.Path({str(target)!r}).write_text('{{}}')"],
            cwd=tmp_path,
            telemetry_dir=tel,
            channels=_channels(git=False),
            vram_probe=_NO_VRAM,
        )
        run = json.loads(Path(record.manifest_path).read_text())["run"]
        assert run["channels"]["runner.git"] is False
        assert "git" not in run


class TestRunnerVerbs:
    """The verbs' argv and cwd, with run_workflow stubbed: never a real suite/benchmark run."""

    def _invoke(self, monkeypatch, tmp_path, argv):
        from tool.devtool import main
        from tool.host import runner

        calls = []

        def fake(verb, command, **kwargs):
            calls.append((verb, command, kwargs))
            return RunRecord(verb, command, str(kwargs["cwd"]), 0, 0.0, 1.0, channels=kwargs["channels"])

        monkeypatch.setattr(runner, "run_workflow", fake)
        code = main(["--workspace", str(tmp_path / "ws"), *argv])
        return code, calls

    def test_test_verb_runs_pytest_from_repo_root(self, monkeypatch, tmp_path):
        from tool.cli.track_d import REPO_ROOT

        monkeypatch.setattr("tool.host.workspace.save_last_workspace", lambda root: None)
        code, calls = self._invoke(
            monkeypatch,
            tmp_path,
            ["test", "dev/test/development", "--channels", "system=off,git=off", "--channel", "telemetry=off"],
        )
        assert code == 0
        verb, command, kwargs = calls[0]
        assert command[:3] == [sys.executable, "-m", "pytest"]
        assert "dev/test/development" in command
        assert kwargs["cwd"] == REPO_ROOT and (REPO_ROOT / "justfile").exists()
        assert kwargs["channels"]["runner.system"] is False
        assert kwargs["channels"]["runner.git"] is False
        assert kwargs["channels"]["runner.telemetry"] is False
        assert kwargs["channels"]["runner.process_tree"] is True

    def test_verb_prints_captured_output(self, monkeypatch, tmp_path, capsys):
        from tool.devtool import main
        from tool.host import runner

        monkeypatch.setattr("tool.host.workspace.save_last_workspace", lambda root: None)

        def fake(verb, command, **kwargs):
            rec = RunRecord(verb, command, str(kwargs["cwd"]), 1, 0.0, 1.0, channels=kwargs["channels"])
            rec.stdout, rec.stderr = "FAILED test_x.py::test_y\n", "warning: boom"
            return rec

        monkeypatch.setattr(runner, "run_workflow", fake)
        assert main(["--workspace", str(tmp_path / "ws"), "test"]) == 1
        captured = capsys.readouterr()
        assert "FAILED test_x.py::test_y" in captured.out and "warning: boom" in captured.err
        assert main(["--workspace", str(tmp_path / "ws"), "test", "--json"]) == 1
        assert json.loads(capsys.readouterr().out)["stdout"] == "FAILED test_x.py::test_y\n"

    def test_test_verb_rejects_options_and_outside_paths(self, monkeypatch, tmp_path):
        monkeypatch.setattr("tool.host.workspace.save_last_workspace", lambda root: None)
        for bad in (["--", "-k", "x"], ["/etc"], ["../.."]):
            code, calls = self._invoke(monkeypatch, tmp_path, ["test", *bad])
            assert code == 2 and not calls

    def test_settings_file_selects_channels(self, monkeypatch, tmp_path):
        from tool.host.settings import Settings

        monkeypatch.setattr("tool.host.workspace.save_last_workspace", lambda root: None)
        Settings(channel_enabled={"runner.process_tree": False}).save(tmp_path / "ws" / "settings.json")
        _, calls = self._invoke(monkeypatch, tmp_path, ["build"])
        assert calls[0][1] == ["just", "build-base"]
        assert calls[0][2]["channels"]["runner.process_tree"] is False

    def test_bench_run_maps_to_a_fixed_subset(self, monkeypatch, tmp_path):
        from tool.cli.track_d import BENCH_SUBSETS

        monkeypatch.setattr("tool.host.workspace.save_last_workspace", lambda root: None)
        _, calls = self._invoke(monkeypatch, tmp_path, ["bench", "run", "asp-smoke"])
        verb, command, _ = calls[0]
        assert verb == "bench"
        assert command == BENCH_SUBSETS["asp-smoke"]
        assert command[:2] == ["just", "asp-benchmark-tests"] and len(command) == 7
        code, calls = self._invoke(monkeypatch, tmp_path, ["bench", "run", "--list"])
        assert code == 0 and not calls
