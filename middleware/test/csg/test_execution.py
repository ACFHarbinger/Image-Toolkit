"""Tests for native-worker crash containment and metadata-only diagnostics."""

from __future__ import annotations

import json
import pickle
from pathlib import Path
from threading import Event

import numpy as np
import pytest
from middleware.src.csg.execution import (
    IsolatedRunner,
    JobCancelled,
    JobRequest,
    JobTimedOut,
    Operation,
    PersistentIsolatedRunner,
    PluginTarget,
    WorkerCrashed,
    WorkerFailure,
    _receive,
    adaptive_timeout,
    default_diagnostics_path,
    plain_result,
)


def test_deliberate_worker_crash_does_not_kill_host_and_next_job_succeeds():
    runner = IsolatedRunner(maximum_timeout_seconds=5, diagnostics_enabled=False)

    with pytest.raises(WorkerCrashed, match="exit.*86"):
        runner.run(JobRequest(Operation._TEST_CRASH))

    assert runner.run(JobRequest(Operation.HEALTH_CHECK)) == "ok"


def test_timeout_terminates_hung_worker_and_runner_recovers():
    runner = IsolatedRunner(maximum_timeout_seconds=0.05, diagnostics_enabled=False)

    with pytest.raises(JobTimedOut):
        runner.run(JobRequest(Operation._TEST_HANG))

    runner.maximum_timeout_seconds = 5
    assert runner.run(JobRequest(Operation.HEALTH_CHECK)) == "ok"


def test_pre_requested_cancellation_is_deterministic():
    cancel = Event()
    cancel.set()

    with pytest.raises(JobCancelled):
        IsolatedRunner(diagnostics_enabled=False).run(JobRequest(Operation._TEST_HANG), cancel)


def test_adaptive_timeout_is_operation_specific_and_user_capped():
    inputs = {"gray_stack": np.zeros((4, 100, 100), dtype=np.uint8)}
    temporal = adaptive_timeout(JobRequest(Operation.TEMPORAL_COLORIZE, inputs), 60)
    scribble = adaptive_timeout(JobRequest(Operation.SCRIBBLE_COLORIZE, inputs), 60)

    assert temporal > scribble
    assert adaptive_timeout(JobRequest(Operation.TEMPORAL_COLORIZE, inputs), 3) == 3


def test_diagnostics_include_shapes_but_neither_pixels_nor_filenames(tmp_path):
    diagnostics = tmp_path / "diagnostics.jsonl"
    artwork = np.full((2, 3), 217, dtype=np.uint8)
    runner = IsolatedRunner(diagnostics_path=diagnostics)

    assert runner.run(JobRequest(Operation.HEALTH_CHECK, {"artwork": artwork})) == "ok"

    text = diagnostics.read_text()
    record = json.loads(text)
    assert record["dimensions"] == {"artwork": [2, 3]}
    assert "217" not in text
    assert "filename" not in text


def test_diagnostics_default_to_xdg_state_and_rotate_by_size(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    path = default_diagnostics_path()
    runner = IsolatedRunner(diagnostic_max_bytes=1)
    assert runner.diagnostics_path == path

    runner.run(JobRequest(Operation.HEALTH_CHECK))
    runner.run(JobRequest(Operation.HEALTH_CHECK))

    assert path.exists()
    assert path.with_suffix(".jsonl.previous").exists()


def test_diagnostics_can_be_disabled():
    assert IsolatedRunner(diagnostics_enabled=False).diagnostics_path is None


def test_persistent_runner_reuses_healthy_worker_and_restarts_after_crash():
    runner = PersistentIsolatedRunner(diagnostics_enabled=False, maximum_timeout_seconds=5)
    try:
        assert runner.run(JobRequest(Operation.HEALTH_CHECK)) == "ok"
        first_pid = runner.worker_pid
        assert runner.run(JobRequest(Operation.HEALTH_CHECK)) == "ok"
        assert runner.worker_pid == first_pid

        with pytest.raises(WorkerCrashed):
            runner.run(JobRequest(Operation._TEST_CRASH))
        assert runner.worker_pid is None

        assert runner.run(JobRequest(Operation.HEALTH_CHECK)) == "ok"
        assert runner.worker_pid != first_pid
    finally:
        runner.close()


def test_persistent_runner_timeout_discards_worker():
    runner = PersistentIsolatedRunner(diagnostics_enabled=False, maximum_timeout_seconds=0.05)
    with pytest.raises(JobTimedOut):
        runner.run(JobRequest(Operation._TEST_HANG))
    assert runner.worker_pid is None
    runner.close()


class _Reply:
    def __init__(self, payload):
        self.data = pickle.dumps(payload)

    def recv_bytes(self):
        return self.data


_PLUGIN_REQUEST = JobRequest(
    "op", plugin=PluginTarget(plugin_id="p", plugin_version="1", root="/x", entry="/x/p.py", callable_name="op")
)


def test_plugin_replies_rebuild_only_plain_data():
    array = np.arange(6, dtype=np.float32).reshape(2, 3)
    ok, payload = _receive(_Reply((True, {"a": array, "b": [1, "x", None]})), _PLUGIN_REQUEST)

    assert ok
    np.testing.assert_array_equal(payload["a"], array)
    assert payload["b"] == [1, "x", None]
    hostile_replies = (
        (True, Path("/")),
        (True, Event),
        (True, np.array([Path("/")], dtype=object)),
        (True, np.array([1, "x"], dtype=object)),
    )
    for hostile in hostile_replies:
        with pytest.raises(WorkerFailure, match="sent a disallowed result"):
            _receive(_Reply(hostile), _PLUGIN_REQUEST)


def test_plain_result_converts_numpy_scalars_and_rejects_objects():
    assert plain_result({"n": np.int64(3), "t": (np.float32(0.5),)}) == {"n": 3, "t": (0.5,)}
    with pytest.raises(TypeError, match="unsupported dtype object"):
        plain_result(np.array([None], dtype=object))
    with pytest.raises(TypeError, match="non-string keys"):
        plain_result({1: "x"})
