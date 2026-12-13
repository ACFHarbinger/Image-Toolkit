"""Plugin-operation registry: manifests, pre-launch validation, isolation and lifecycle (#1055)."""

from __future__ import annotations

import json
import os
import socket
import urllib.request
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
)
from middleware.src.csg.plugins import (
    CSG_PLUGIN_API_VERSION,
    IncompatiblePlugin,
    InvalidManifest,
    OutputSchemaError,
    PermissionApprovalRequired,
    PluginDisabled,
    PluginError,
    PluginNotFound,
    PluginQuarantined,
    PluginRegistry,
    SchemaValidationError,
    UnknownOperation,
    default_plugins_dir,
    load_manifest,
)
from middleware.src.csg.plugins.__main__ import main as cli
from middleware.src.csg.plugins.manifest import parse_version, version_satisfies
from middleware.src.csg.plugins.schema import check_schema, validate

PLUGIN_ID = "example.tools"

PLUGIN_CODE = """
import os
import time

import numpy as np

VERSION = {version!r}


def invert(image):
    return 255 - image


def pid():
    return os.getpid()


def version():
    return VERSION


def crash():
    os._exit(86)


def hang():
    time.sleep(60)


def fail():
    raise ValueError("plugin rejected its input")


def opaque():
    class Opaque:
        pass

    return Opaque()


def big():
    return np.full((512, 512, 3), 7, dtype=np.uint8)


def spawn():
    import subprocess

    return subprocess.run(["true"], check=False).returncode


def connect():
    import socket

    socket.create_connection(("127.0.0.1", 9), timeout=1)


def write(path):
    with open(path, "w") as handle:
        handle.write("x")
    return path


def signal_host():
    os.kill(os.getppid(), 0)


def cuda_env():
    return os.environ.get("CUDA_VISIBLE_DEVICES")
"""

IMAGE = {"type": "ndarray", "dtype": "uint8", "ndim": 2}


def _operations() -> dict:
    plain = {"input_schema": {"type": "object", "additionalProperties": False}, "output_schema": {}}
    return {
        "invert": {
            "input_schema": {
                "type": "object",
                "required": ["image"],
                "properties": {"image": IMAGE},
                "additionalProperties": False,
            },
            "output_schema": IMAGE,
            "timeout_seconds": 30,
        },
        "pid": {**plain, "output_schema": {"type": "integer"}, "timeout_seconds": 30},
        "pid_persistent": {
            **plain,
            "callable": "pid",
            "interaction_class": "persistent",
            "output_schema": {"type": "integer"},
            "timeout_seconds": 30,
        },
        "version": {**plain, "output_schema": {"type": "string"}, "timeout_seconds": 30},
        "crash": {**plain, "timeout_seconds": 30},
        "hang": {**plain, "timeout_seconds": 0.5},
        "fail": {**plain, "timeout_seconds": 30},
        "opaque": {**plain, "timeout_seconds": 30},
        "big": {**plain, "output_schema": {"type": "ndarray", "shape": [512, 512, 3]}, "timeout_seconds": 30},
        "wrong_output": {**plain, "callable": "pid", "output_schema": {"type": "string"}, "timeout_seconds": 30},
    }


def make_plugin(
    base: Path,
    version: str = "1.0.0",
    api_version: str = ">=1.0,<2",
    plugin_id: str = PLUGIN_ID,
    directory: str | None = None,
    **overrides,
) -> Path:
    root = base / (directory or f"{plugin_id}-{version}")
    root.mkdir(parents=True)
    (root / "plugin.py").write_text(PLUGIN_CODE.format(version=version))
    manifest = {
        "manifest_version": 1,
        "plugin_id": plugin_id,
        "plugin_version": version,
        "api_version": api_version,
        "entry": "plugin.py",
        "operations": _operations(),
        **overrides,
    }
    (root / "manifest.json").write_text(json.dumps(manifest))
    return root


@pytest.fixture(autouse=True)
def _isolated_xdg(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))


@pytest.fixture
def registry(tmp_path):
    with PluginRegistry(
        plugins_dir=tmp_path / "plugins", state_dir=tmp_path / "state", quarantine_threshold=2
    ) as instance:
        yield instance


@pytest.fixture
def installed(registry, tmp_path):
    registry.install(make_plugin(tmp_path / "sources"))
    registry.enable(PLUGIN_ID)
    return registry


@pytest.fixture
def no_launch(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("a worker was launched")

    monkeypatch.setattr(IsolatedRunner, "run", refuse)
    monkeypatch.setattr(PersistentIsolatedRunner, "run", refuse)


def _records(registry: PluginRegistry) -> list[dict]:
    return [json.loads(line) for line in registry.diagnostics_path.read_text().splitlines()]


# --- running ---------------------------------------------------------------


def test_valid_operation_runs_in_a_worker_and_logs_plugin_metadata(installed):
    image = np.arange(12, dtype=np.uint8).reshape(3, 4)

    result = installed.run(PLUGIN_ID, "invert", {"image": image})

    np.testing.assert_array_equal(result, 255 - image)
    assert installed.run(PLUGIN_ID, "pid") != os.getpid()
    job = next(record for record in _records(installed) if record.get("operation") == "invert")
    assert job["plugin_id"] == PLUGIN_ID
    assert job["outcome"] == "ok"
    assert job["dimensions"] == {"image": [3, 4]}


def test_large_result_is_drained_while_the_fresh_worker_runs(installed):
    result = installed.run(PLUGIN_ID, "big")

    assert result.shape == (512, 512, 3)
    assert int(result[0, 0, 0]) == 7


def test_persistent_operation_reuses_its_worker_and_fresh_does_not(installed):
    first = installed.run(PLUGIN_ID, "pid_persistent")

    assert installed.run(PLUGIN_ID, "pid_persistent") == first
    assert first != os.getpid()
    assert installed.run(PLUGIN_ID, "pid") != installed.run(PLUGIN_ID, "pid")


def test_disable_stops_persistent_worker(installed):
    first = installed.run(PLUGIN_ID, "pid_persistent")
    installed.disable(PLUGIN_ID)
    installed.enable(PLUGIN_ID)

    assert installed.run(PLUGIN_ID, "pid_persistent") != first


def test_registry_and_workers_need_no_network(tmp_path, monkeypatch):
    def offline(*_args, **_kwargs):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    monkeypatch.setattr(socket, "create_connection", offline)
    monkeypatch.setattr(socket, "getaddrinfo", offline)
    monkeypatch.setattr(urllib.request, "urlopen", offline)

    with PluginRegistry(plugins_dir=tmp_path / "plugins", state_dir=tmp_path / "state") as registry:
        registry.install(make_plugin(tmp_path / "sources"))
        registry.enable(PLUGIN_ID)
        assert registry.describe()[0]["status"] == "enabled"
        assert registry.run(PLUGIN_ID, "version") == "1.0.0"
        assert isinstance(registry.run(PLUGIN_ID, "pid_persistent"), int)


def test_plugin_objects_never_reach_the_host(installed):
    with pytest.raises(WorkerFailure, match="plugin returned Opaque"):
        installed.run(PLUGIN_ID, "opaque")


def test_output_schema_mismatch_is_reported(installed):
    with pytest.raises(OutputSchemaError, match="result: expected string, got integer"):
        installed.run(PLUGIN_ID, "wrong_output")


# --- best-effort permission guard -------------------------------------------


@pytest.fixture
def guarded(registry, tmp_path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    plain = {"input_schema": {"type": "object"}, "output_schema": {}, "timeout_seconds": 30}
    operations = {
        "spawn": plain,
        "spawn_allowed": {**plain, "callable": "spawn", "permissions": {"subprocess": True}},
        "connect": plain,
        "write": {**plain, "permissions": {"filesystem": [str(allowed)]}},
        "signal_host": {**plain, "permissions": {"subprocess": True}},
        "cuda_env": plain,
        "cuda_env_gpu": {**plain, "callable": "cuda_env", "permissions": {"gpu": True}},
    }
    registry.install(make_plugin(tmp_path / "sources", operations=operations))
    registry.enable(PLUGIN_ID)
    return registry, allowed


def test_guard_blocks_undeclared_subprocess_network_and_host_signals(guarded):
    registry, _ = guarded

    with pytest.raises(WorkerFailure, match="PermissionError: plugin example.tools may not start processes"):
        registry.run(PLUGIN_ID, "spawn")
    assert registry.run(PLUGIN_ID, "spawn_allowed") == 0
    with pytest.raises(WorkerFailure, match="runs offline; network access is blocked"):
        registry.run(PLUGIN_ID, "connect")
    with pytest.raises(WorkerFailure, match="may not signal process"):
        registry.run(PLUGIN_ID, "signal_host")
    assert registry.describe()[0]["consecutive_failures"] == 0


def test_guard_limits_writes_to_declared_directories(guarded, tmp_path):
    registry, allowed = guarded
    outside = tmp_path / "outside.txt"

    assert registry.run(PLUGIN_ID, "write", {"path": str(allowed / "ok.txt")}) == str(allowed / "ok.txt")
    assert (allowed / "ok.txt").read_text() == "x"
    with pytest.raises(WorkerFailure, match="may not write to"):
        registry.run(PLUGIN_ID, "write", {"path": str(outside)})
    assert not outside.exists()
    (allowed / "escape").symlink_to(tmp_path)
    with pytest.raises(WorkerFailure, match="may not write to"):
        registry.run(PLUGIN_ID, "write", {"path": str(allowed / "escape" / "outside.txt")})
    assert not outside.exists()


def test_guard_hides_gpus_unless_declared(guarded, monkeypatch):
    registry, _ = guarded
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")

    assert registry.run(PLUGIN_ID, "cuda_env") == ""
    assert registry.run(PLUGIN_ID, "cuda_env_gpu") == "0"


def test_plugin_bound_persistent_worker_refuses_other_jobs(tmp_path):
    root = make_plugin(tmp_path)
    target = PluginTarget(
        plugin_id=PLUGIN_ID,
        plugin_version="1.0.0",
        root=str(root),
        entry=str(root / "plugin.py"),
        callable_name="version",
    )
    with PersistentIsolatedRunner(diagnostics_enabled=False, maximum_timeout_seconds=30) as runner:
        assert runner.run(JobRequest("version", plugin=target)) == "1.0.0"
        with pytest.raises(WorkerFailure, match="worker is bound to example.tools:version"):
            runner.run(JobRequest(Operation.HEALTH_CHECK))


# --- refused before launch -------------------------------------------------


def test_incompatible_manifest_is_rejected_before_launch(registry, tmp_path, no_launch):
    root = make_plugin(registry.plugins_dir, api_version=">=2.0", directory=PLUGIN_ID)

    assert registry.describe()[0]["status"] == "incompatible"
    with pytest.raises(IncompatiblePlugin, match=f"host provides {CSG_PLUGIN_API_VERSION}"):
        registry.enable(PLUGIN_ID)
    with pytest.raises(IncompatiblePlugin):
        registry.run(PLUGIN_ID, "version")
    with pytest.raises(IncompatiblePlugin):
        PluginRegistry(plugins_dir=tmp_path / "other", state_dir=tmp_path / "s2").install(root)


@pytest.mark.parametrize(
    ("operation", "inputs", "error", "message"),
    [
        ("missing", {}, UnknownOperation, "no operation 'missing'; it declares: big, crash"),
        ("invert", {}, SchemaValidationError, "inputs: missing required field 'image'"),
        ("invert", {"image": np.zeros((2, 2, 3), np.uint8)}, SchemaValidationError, "expected ndim 2"),
        ("invert", {"image": np.zeros((2, 2), np.float32)}, SchemaValidationError, "expected dtype uint8"),
        ("pid", {"extra": 1}, SchemaValidationError, "unexpected field 'extra'"),
    ],
)
def test_invalid_requests_fail_before_launch(installed, no_launch, operation, inputs, error, message):
    with pytest.raises(error, match=message):
        installed.run(PLUGIN_ID, operation, inputs)


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"f": os.getcwd}, "options contain builtin_function_or_method"),
        ({"paths": [Path("/")]}, "options contain PosixPath"),
        ({"a": np.array([None], dtype=object)}, "options contain an array of unsupported dtype object"),
        ({"d": {1: "x"}}, "options contain a dict with non-string keys"),
    ],
)
def test_non_plain_options_fail_before_launch(installed, no_launch, options, message):
    # options_schema defaults to {"type": "object"}, which accepts any value.
    with pytest.raises(SchemaValidationError, match=message):
        installed.run(PLUGIN_ID, "version", options=options)


def test_unknown_and_disabled_plugins_fail_before_launch(registry, tmp_path, no_launch):
    with pytest.raises(PluginNotFound, match="install it with"):
        registry.run("nobody.here", "anything")
    with pytest.raises(PluginNotFound):
        registry.run("../escape", "anything")

    registry.install(make_plugin(tmp_path / "sources"))
    with pytest.raises(PluginDisabled, match=f"enable {PLUGIN_ID}"):
        registry.run(PLUGIN_ID, "version")


def test_unknown_builtin_operation_is_rejected_before_launch():
    with pytest.raises(ValueError, match="unknown built-in operation 'no_such_op'"):
        JobRequest("no_such_op")
    assert JobRequest("health_check").operation is Operation.HEALTH_CHECK


# --- quarantine ------------------------------------------------------------


def test_crashing_plugin_leaves_host_alive_and_is_quarantined(installed, tmp_path, monkeypatch):
    for _ in range(installed.quarantine_threshold):
        with pytest.raises(WorkerCrashed, match="example.tools:crash worker exited with code 86"):
            installed.run(PLUGIN_ID, "crash")

    with pytest.raises(PluginQuarantined, match="unquarantine example.tools"):
        installed.run(PLUGIN_ID, "version")

    reopened = PluginRegistry(plugins_dir=installed.plugins_dir, state_dir=tmp_path / "state")
    assert reopened.describe()[0]["status"] == "quarantined"
    with pytest.raises(PluginQuarantined):
        reopened.run(PLUGIN_ID, "version")
    assert IsolatedRunner(diagnostics_enabled=False).run(JobRequest(Operation.HEALTH_CHECK)) == "ok"

    transitions = [record for record in _records(installed) if record.get("event") == "plugin_state"]
    assert [record["transition"] for record in transitions] == ["installed", "enabled", "quarantined"]
    assert "2 consecutive crashes or timeouts" in transitions[-1]["detail"]
    assert str(tmp_path) not in json.dumps(transitions)

    reopened.unquarantine(PLUGIN_ID)
    assert reopened.run(PLUGIN_ID, "version") == "1.0.0"


def test_timeouts_count_toward_quarantine(installed):
    for _ in range(installed.quarantine_threshold):
        with pytest.raises(JobTimedOut):
            installed.run(PLUGIN_ID, "hang")

    assert installed.describe()[0]["status"] == "quarantined"


def test_plugin_errors_cancellation_and_success_do_not_accumulate(installed):
    cancel = Event()
    cancel.set()

    with pytest.raises(WorkerCrashed):
        installed.run(PLUGIN_ID, "crash")
    with pytest.raises(WorkerFailure, match="ValueError: plugin rejected its input"):
        installed.run(PLUGIN_ID, "fail")
    with pytest.raises(JobCancelled):
        installed.run(PLUGIN_ID, "hang", cancel=cancel)
    assert installed.describe()[0]["consecutive_failures"] == 1

    installed.run(PLUGIN_ID, "version")
    assert installed.describe()[0]["consecutive_failures"] == 0
    with pytest.raises(WorkerCrashed):
        installed.run(PLUGIN_ID, "crash")
    assert installed.describe()[0]["status"] == "enabled"


# --- install, upgrade, permissions -----------------------------------------


def test_upgrade_compares_versions_numerically(installed, tmp_path):
    sources = tmp_path / "sources"

    with pytest.raises(PluginError, match="is not newer"):
        installed.install(make_plugin(sources, version="1.0.0", directory="again"))
    with pytest.raises(PluginError, match="is not newer"):
        installed.install(make_plugin(sources, version="0.9.0"))

    installed.install(make_plugin(sources, version="1.9.0"))
    installed.install(make_plugin(sources, version="1.10.0"))

    assert installed.describe()[0]["status"] == "enabled"
    assert installed.run(PLUGIN_ID, "version") == "1.10.0"
    installed.install(make_plugin(sources, version="1.2.0"), force=True)
    assert installed.run(PLUGIN_ID, "version") == "1.2.0"


def test_upgrade_restarts_persistent_worker_with_new_code(installed, tmp_path):
    first = installed.run(PLUGIN_ID, "pid_persistent")
    installed.install(make_plugin(tmp_path / "sources", version="1.1.0"))

    assert installed.run(PLUGIN_ID, "pid_persistent") != first


def test_new_permissions_need_approval_and_upgrade_lifts_quarantine(installed, tmp_path, no_launch):
    operations = _operations()
    operations["version"]["permissions"] = {"gpu": True, "filesystem": ["~/plugin-cache"]}
    sources = tmp_path / "sources"
    installed.state.update(PLUGIN_ID, lambda state: setattr(state, "quarantined_version", "1.0.0"))

    installed.install(make_plugin(sources, version="2.0.0", operations=operations))

    listing = installed.describe()[0]
    assert listing["status"] == "needs-approval"
    version_op = next(op for op in listing["operations"] if op["name"] == "version")
    assert version_op["permissions"] == {"filesystem": ["~/plugin-cache"], "gpu": True, "subprocess": False}
    with pytest.raises(PermissionApprovalRequired, match="gpu, write ~/plugin-cache"):
        installed.run(PLUGIN_ID, "version")

    installed.enable(PLUGIN_ID)
    assert installed.describe()[0]["status"] == "enabled"


def test_discovery_reports_broken_plugins_without_hiding_others(registry, tmp_path):
    plugins = registry.plugins_dir
    make_plugin(plugins, directory=PLUGIN_ID)
    make_plugin(plugins, plugin_id="other.plugin", directory="misnamed")
    (plugins / "broken").mkdir()
    (plugins / "broken" / "manifest.json").write_text("{not json")

    statuses = {entry["plugin_id"]: (entry["status"], entry["reason"]) for entry in registry.describe()}

    assert statuses[PLUGIN_ID] == ("disabled", None)
    assert statuses["misnamed"][0] == "invalid"
    assert "rename the directory to other.plugin" in statuses["misnamed"][1]
    assert statuses["broken"][0] == "invalid"
    with pytest.raises(InvalidManifest):
        registry.run("broken", "anything")


def test_default_locations_follow_xdg(tmp_path):
    registry = PluginRegistry()

    assert registry.plugins_dir == default_plugins_dir() == tmp_path / "xdg-data" / "cel-shaded-generator" / "plugins"
    assert registry.state.path == tmp_path / "xdg-state" / "cel-shaded-generator" / "plugins.json"
    assert registry.diagnostics_path == registry.state.path.with_name("diagnostics.jsonl")


# --- manifest and schema validation ----------------------------------------


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"plugin_id": "Bad Id"}, "plugin_id 'Bad Id' must match"),
        ({"entry": "../plugin.py"}, "must be a relative .py path"),
        ({"entry": "/etc/passwd.py"}, "must be a relative .py path"),
        ({"manifest_version": 2}, "manifest_version 2 is not supported"),
        ({"plugin_version": "1.0-beta"}, "is not a version like 1.2.0"),
        ({"api_version": "~1.0"}, "is not a version clause"),
        ({"permisions": {}}, "unknown field 'permisions'"),
        ({"operations": {"op": {"input_schema": {}, "output_schema": {"oneOf": []}}}}, "unsupported schema keyword"),
        ({"operations": {"op": {"input_schema": {}}}}, "missing required field 'output_schema'"),
        (
            {"operations": {"op": {"input_schema": {}, "output_schema": {}, "permissions": {"network": True}}}},
            "unknown permission 'network'",
        ),
        (
            {"operations": {"op": {"input_schema": {}, "output_schema": {}, "interaction_class": "pooled"}}},
            "'interaction_class' must be one of fresh, persistent",
        ),
    ],
)
def test_manifest_problems_are_actionable(tmp_path, overrides, message):
    root = make_plugin(tmp_path, **overrides)

    with pytest.raises(InvalidManifest, match=message):
        load_manifest(root)


def test_entry_symlink_cannot_escape_the_plugin_directory(tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("")
    root = make_plugin(tmp_path, entry="link.py")
    (root / "link.py").symlink_to(outside)

    with pytest.raises(InvalidManifest, match="resolves outside the plugin directory"):
        load_manifest(root)


def test_version_ranges():
    assert parse_version("1.10.0") > parse_version("1.9.0")
    assert version_satisfies("1.0", ">=1.0,<2")
    assert version_satisfies("1.4.2", ">1.4, <1.5")
    assert not version_satisfies("2.0", ">=1.0,<2")
    assert version_satisfies("1.0.0", "1")


def test_schema_subset():
    schema = {
        "type": "object",
        "properties": {
            "mask": {"type": "ndarray", "dtype": ["bool", "uint8"], "shape": [None, 3]},
            "mode": {"enum": ["fast", "exact"]},
            "radius": {"type": "integer", "minimum": 1, "maximum": 8},
            "palette": {"type": "array", "items": {"type": "string"}, "maxItems": 2},
            "seed": {"anyOf": [{"type": "null"}, {"type": "integer"}]},
        },
    }
    check_schema(schema, "inputs")
    validate(
        {"mask": np.zeros((5, 3), bool), "mode": "fast", "radius": np.int64(2), "palette": ["a"], "seed": None},
        schema,
        "inputs",
    )
    for value, message in [
        ({"mask": np.zeros((5, 4), bool)}, r"inputs.mask: expected shape \[None, 3\]"),
        ({"mode": "slow"}, "inputs.mode: must be one of"),
        ({"radius": 9}, "inputs.radius: must be <= 8"),
        ({"radius": True}, "inputs.radius: expected integer, got boolean"),
        ({"palette": ["a", "b", "c"]}, "allows at most 2 items"),
        ({"seed": "x"}, "inputs.seed: matches none of the allowed forms"),
    ]:
        with pytest.raises(SchemaValidationError, match=message):
            validate(value, schema, "inputs")


# --- CLI -------------------------------------------------------------------


def test_cli_lists_and_manages_plugins(tmp_path, capsys):
    base = ["--plugins-dir", str(tmp_path / "plugins"), "--state-dir", str(tmp_path / "state")]
    source = make_plugin(tmp_path / "sources")

    assert cli([*base, "install", str(source)]) == 0
    assert cli([*base, "enable", PLUGIN_ID]) == 0
    assert "invert: none" in capsys.readouterr().out
    assert cli([*base, "list"]) == 0
    text = capsys.readouterr().out
    assert f"{PLUGIN_ID} 1.0.0  enabled" in text
    assert "pid_persistent  persistent  permissions: none" in text

    assert cli([*base, "disable", PLUGIN_ID]) == 0
    assert cli([*base, "unquarantine", PLUGIN_ID]) == 0
    capsys.readouterr()
    assert cli([*base, "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["status"] == "disabled"

    assert cli([*base, "enable", "missing.plugin"]) == 1
    assert "no plugin 'missing.plugin'" in capsys.readouterr().err
