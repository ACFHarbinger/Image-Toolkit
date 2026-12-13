"""Crash-contained execution boundary for native-heavy solver operations."""

from __future__ import annotations

import importlib.util
import io
import json
import multiprocessing as mp
import os
import pickle
import sys
import time
import traceback
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from threading import Event, Lock
from typing import Any, Protocol

import numpy as np

DEFAULT_DIAGNOSTIC_MAX_BYTES = 20 * 1024 * 1024
DEFAULT_DIAGNOSTIC_MAX_AGE_DAYS = 7


def default_diagnostics_path() -> Path:
    """Return the local XDG-compatible diagnostics path without creating it."""
    state_root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return state_root / "cel-shaded-generator" / "diagnostics.jsonl"


class Operation(StrEnum):
    """Stable operation identifiers shared by desktop and plugin hosts."""

    SCRIBBLE_COLORIZE = "scribble_colorize"
    SCREENTONE_COLORIZE = "screentone_colorize"
    REFERENCE_COLORIZE = "reference_colorize"
    TEMPORAL_COLORIZE = "temporal_colorize"
    INCREMENTAL_COLORIZE = "incremental_colorize"
    ARAP_DEFORM = "arap_deform"
    HEALTH_CHECK = "health_check"
    _TEST_CRASH = "_test_crash"
    _TEST_HANG = "_test_hang"


@dataclass(frozen=True, slots=True)
class PluginTarget:
    """Where a worker finds a plugin operation; only strings and flags cross the pipe."""

    plugin_id: str
    plugin_version: str
    root: str
    entry: str
    callable_name: str
    timeout_seconds: float | None = None
    filesystem: tuple[str, ...] = ()
    gpu: bool = False
    subprocess: bool = False


@dataclass(slots=True)
class JobRequest:
    """Serializable, GUI-independent native job contract."""

    operation: Operation | str
    inputs: dict[str, Any] = field(default_factory=dict)
    options: dict[str, Any] = field(default_factory=dict)
    plugin: PluginTarget | None = None

    def __post_init__(self) -> None:
        if self.plugin is not None:
            self.operation = str(self.operation)
            return
        try:
            self.operation = Operation(self.operation)
        except ValueError:
            raise ValueError(
                f"unknown built-in operation {self.operation!r}; plugin operations run through PluginRegistry.run"
            ) from None

    @property
    def label(self) -> str:
        """Operation name for messages, qualified by plugin id for plugin jobs."""
        name = str(self.operation)
        return f"{self.plugin.plugin_id}:{name}" if self.plugin is not None else name


class WorkerFailure(RuntimeError):
    """Base class for isolated-worker failures."""


class WorkerCrashed(WorkerFailure):
    """Raised when a native worker exits without returning a result."""


class JobTimedOut(WorkerFailure):
    """Raised after the adaptive, user-capped timeout expires."""


class JobCancelled(WorkerFailure):
    """Raised when the host requests cancellation."""


class _StoppableProcess(Protocol):
    def terminate(self) -> None: ...

    def kill(self) -> None: ...

    def join(self, timeout: float | None = None) -> None: ...

    def is_alive(self) -> bool: ...


def adaptive_timeout(request: JobRequest, maximum_seconds: float) -> float:
    """Estimate an operation timeout from input size, capped by user policy."""
    pixels = sum(int(value.size) for value in request.inputs.values() if isinstance(value, np.ndarray))
    if request.plugin is not None and request.plugin.timeout_seconds is not None:
        return min(maximum_seconds, request.plugin.timeout_seconds + pixels / 250_000)
    base = {
        Operation.SCRIBBLE_COLORIZE: 5.0,
        Operation.SCREENTONE_COLORIZE: 8.0,
        Operation.REFERENCE_COLORIZE: 8.0,
        Operation.TEMPORAL_COLORIZE: 15.0,
        Operation.ARAP_DEFORM: 5.0,
    }.get(request.operation, 2.0)
    return min(maximum_seconds, base + pixels / 250_000)


def _dispatch(request: JobRequest) -> Any:
    if request.plugin is not None or _BOUND_TARGET is not None:
        return _dispatch_plugin(request)
    from middleware.src.csg.colorization.colorization import colorize_scribble
    from middleware.src.csg.colorization.graph_cut import graph_cut_temporal_refine
    from middleware.src.csg.colorization.optimal_transport import colorize_reference
    from middleware.src.csg.colorization.screentone import colorize_scribble_screentone
    from middleware.src.csg.rigging.arap import arap_deform
    from middleware.src.csg.temporal.quadtree import colorize_region_incremental
    from middleware.src.csg.temporal.temporal import colorize_scribble_sequence

    if request.operation == Operation.SCRIBBLE_COLORIZE:
        return colorize_scribble(**request.inputs, **request.options)
    if request.operation == Operation.SCREENTONE_COLORIZE:
        return colorize_scribble_screentone(**request.inputs, **request.options)
    if request.operation == Operation.REFERENCE_COLORIZE:
        return colorize_reference(**request.inputs, **request.options)
    if request.operation == Operation.TEMPORAL_COLORIZE:
        refine = request.options.get("refine", False)
        options = {key: value for key, value in request.options.items() if key != "refine"}
        result = colorize_scribble_sequence(**request.inputs, **options)
        return graph_cut_temporal_refine(request.inputs["gray_stack"], result) if refine else result
    if request.operation == Operation.INCREMENTAL_COLORIZE:
        mode = request.options.get("colorize_mode", "scribble")
        options = {key: value for key, value in request.options.items() if key != "colorize_mode"}
        colorize_fn = colorize_scribble_screentone if mode == "screentone" else colorize_scribble
        return colorize_region_incremental(**request.inputs, **options, colorize_fn=colorize_fn)
    if request.operation == Operation.ARAP_DEFORM:
        return arap_deform(**request.inputs, **request.options)
    if request.operation == Operation.HEALTH_CHECK:
        return "ok"
    if request.operation == Operation._TEST_CRASH:
        os._exit(86)
    if request.operation == Operation._TEST_HANG:
        time.sleep(60)
    raise ValueError(f"unsupported operation: {request.operation}")


# Child-only: a worker that ran a plugin job serves only that target afterwards.
_BOUND_TARGET: PluginTarget | None = None
_BOUND_MODULE: Any = None

# Plain data a plugin may return; exact types so no subclass brings its own reduce.
_PLAIN_SCALARS = (type(None), bool, int, float, str, bytes)
_PLAIN_ARRAY_KINDS = frozenset("biufcmMSU")


def _load_plugin(target: PluginTarget) -> Any:
    sys.dont_write_bytecode = True
    if target.root not in sys.path:
        sys.path.insert(0, target.root)
    name = "csg_plugin_" + "".join(ch if ch.isalnum() else "_" for ch in target.plugin_id)
    spec = importlib.util.spec_from_file_location(name, target.entry)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load the entry module of plugin {target.plugin_id}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _dispatch_plugin(request: JobRequest) -> Any:
    global _BOUND_TARGET, _BOUND_MODULE
    if _BOUND_TARGET is None and request.plugin is not None:
        from middleware.src.csg.plugins.permissions import install_guard

        install_guard(request.plugin)
        _BOUND_TARGET = request.plugin
    if request.plugin != _BOUND_TARGET:
        assert _BOUND_TARGET is not None
        raise RuntimeError(f"worker is bound to {_BOUND_TARGET.plugin_id}:{_BOUND_TARGET.callable_name}")
    target = _BOUND_TARGET
    if _BOUND_MODULE is None:
        _BOUND_MODULE = _load_plugin(target)
    function = getattr(_BOUND_MODULE, target.callable_name, None)
    if not callable(function):
        raise AttributeError(f"plugin {target.plugin_id} has no callable {target.callable_name!r} in its entry module")
    return plain_result(function(**request.inputs, **request.options))


def plain_result(value: Any, subject: str = "plugin returned") -> Any:
    """Copy a value into builtins and plain ndarrays, rejecting anything else.

    Guards both directions of the plugin pipe; ``subject`` prefixes the error.
    """
    if type(value) in _PLAIN_SCALARS:
        return value
    if isinstance(value, np.generic):
        return plain_result(value.item(), subject)
    if isinstance(value, np.ndarray):
        array = np.asarray(value)
        if array.dtype.kind not in _PLAIN_ARRAY_KINDS or array.dtype.fields is not None:
            raise TypeError(f"{subject} an array of unsupported dtype {array.dtype}")
        return array
    if type(value) in (list, tuple):
        return type(value)(plain_result(item, subject) for item in value)
    if type(value) is dict:
        if not all(type(key) is str for key in value):
            raise TypeError(f"{subject} a dict with non-string keys")
        return {key: plain_result(item, subject) for key, item in value.items()}
    raise TypeError(
        f"{subject} {type(value).__name__}; values must be numbers, strings, "
        "bytes, lists, tuples, string-keyed dicts or numeric ndarrays"
    )


class _PlainUnpickler(pickle.Unpickler):
    _ALLOWED = frozenset(
        {
            ("numpy._core.multiarray", "_reconstruct"),
            ("numpy.core.multiarray", "_reconstruct"),
            ("numpy", "ndarray"),
            ("numpy", "dtype"),
        }
    )

    def find_class(self, module: str, name: str) -> Any:
        if (module, name) not in self._ALLOWED:
            raise pickle.UnpicklingError(f"plugin result references {module}.{name}")
        return super().find_class(module, name)


def _receive(connection: Any, request: JobRequest) -> Any:
    """Read a worker reply; plugin replies may only rebuild plain data in the host."""
    if request.plugin is None:
        return connection.recv()
    data = connection.recv_bytes()
    try:
        ok, payload = _PlainUnpickler(io.BytesIO(data)).load()
        fields = ("type", "message", "traceback")
        payload = plain_result(payload) if ok else {key: str(payload[key]) for key in fields}
    except Exception as error:
        raise WorkerFailure(f"{request.label} sent a disallowed result: {error}") from None
    return ok, payload


def _worker(connection: Any, request: JobRequest) -> None:
    try:
        connection.send((True, _dispatch(request)))
    except BaseException as error:
        connection.send(
            (
                False,
                {
                    "type": type(error).__name__,
                    "message": str(error),
                    "traceback": traceback.format_exc(),
                },
            )
        )
    finally:
        connection.close()


def _persistent_worker(connection: Any) -> None:
    try:
        while True:
            request = connection.recv()
            if request is None:
                return
            try:
                connection.send((True, _dispatch(request)))
            except BaseException as error:
                connection.send(
                    (
                        False,
                        {
                            "type": type(error).__name__,
                            "message": str(error),
                            "traceback": traceback.format_exc(),
                        },
                    )
                )
    finally:
        connection.close()


def append_diagnostic(
    path: Path,
    record: dict[str, Any],
    max_bytes: int = DEFAULT_DIAGNOSTIC_MAX_BYTES,
    max_age_days: int = DEFAULT_DIAGNOSTIC_MAX_AGE_DAYS,
) -> None:
    """Append one metadata-only JSONL record, rotating the file by size or age first."""
    if path.exists():
        too_large = path.stat().st_size >= max_bytes
        too_old = time.time() - path.stat().st_mtime >= max_age_days * 86400
        if too_large or too_old:
            os.replace(path, path.with_suffix(".jsonl.previous"))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")


def _dimensions(request: JobRequest) -> dict[str, list[int]]:
    return {name: list(value.shape) for name, value in request.inputs.items() if isinstance(value, np.ndarray)}


class IsolatedRunner:
    """Runs each native job in a fresh spawned process for crash containment."""

    def __init__(
        self,
        maximum_timeout_seconds: float = 300,
        diagnostics_path: str | Path | None = None,
        diagnostics_enabled: bool = True,
        diagnostic_max_bytes: int = DEFAULT_DIAGNOSTIC_MAX_BYTES,
        diagnostic_max_age_days: int = DEFAULT_DIAGNOSTIC_MAX_AGE_DAYS,
    ):
        if maximum_timeout_seconds <= 0:
            raise ValueError("maximum_timeout_seconds must be positive")
        self.maximum_timeout_seconds = maximum_timeout_seconds
        self.diagnostics_path = (
            (Path(diagnostics_path) if diagnostics_path else default_diagnostics_path())
            if diagnostics_enabled
            else None
        )
        self.diagnostic_max_bytes = diagnostic_max_bytes
        self.diagnostic_max_age_days = diagnostic_max_age_days
        self._context = mp.get_context("spawn")

    def _log(self, request: JobRequest, outcome: str, elapsed: float, detail: str | None = None) -> None:
        if self.diagnostics_path is None:
            return
        record: dict[str, Any] = {
            "operation": str(request.operation),
            "dimensions": _dimensions(request),
            "elapsed_ms": round(elapsed * 1000, 3),
            "outcome": outcome,
            "detail": detail,
        }
        if request.plugin is not None:
            record["plugin_id"] = request.plugin.plugin_id
            record["plugin_version"] = request.plugin.plugin_version
        append_diagnostic(self.diagnostics_path, record, self.diagnostic_max_bytes, self.diagnostic_max_age_days)

    @staticmethod
    def _stop(process: _StoppableProcess) -> None:
        """Terminate a worker, escalating to SIGKILL after a bounded grace period."""
        process.terminate()
        process.join(0.5)
        if process.is_alive():
            process.kill()
            process.join(0.5)

    def run(self, request: JobRequest, cancel: Event | None = None) -> Any:
        """Execute one request, terminating its process on cancel or timeout."""
        parent, child = self._context.Pipe(duplex=False)
        process = self._context.Process(target=_worker, args=(child, request), daemon=True)
        started = time.monotonic()
        process.start()
        child.close()
        timeout = adaptive_timeout(request, self.maximum_timeout_seconds)
        try:
            # Drain while the worker lives: a reply larger than the pipe buffer
            # blocks the worker's send until the host reads it.
            while not parent.poll(0.01):
                elapsed = time.monotonic() - started
                if not process.is_alive() and not parent.poll():
                    self._log(request, "crashed", elapsed, f"exit code {process.exitcode}")
                    raise WorkerCrashed(f"{request.label} worker exited with code {process.exitcode}")
                if cancel is not None and cancel.is_set():
                    self._stop(process)
                    self._log(request, "cancelled", elapsed)
                    raise JobCancelled(f"{request.label} was cancelled")
                if elapsed >= timeout:
                    self._stop(process)
                    self._log(request, "timeout", elapsed)
                    raise JobTimedOut(f"{request.label} exceeded {timeout:.2f}s")
            elapsed = time.monotonic() - started
            try:
                ok, payload = _receive(parent, request)
            except EOFError:
                self._reap(process)
                self._log(request, "crashed", elapsed, f"exit code {process.exitcode}")
                raise WorkerCrashed(f"{request.label} worker exited with code {process.exitcode}") from None
            except WorkerFailure as error:
                self._log(request, "error", elapsed, str(error))
                raise
            finally:
                self._reap(process)
            if ok:
                self._log(request, "ok", elapsed)
                return payload
            self._log(request, "error", elapsed, payload["traceback"])
            raise WorkerFailure(f"{payload['type']}: {payload['message']}")
        finally:
            parent.close()

    @classmethod
    def _reap(cls, process: _StoppableProcess) -> None:
        process.join(0.5)
        if process.is_alive():
            cls._stop(process)


class PersistentIsolatedRunner(IsolatedRunner):
    """Reuse one isolated worker for latency-sensitive serial operations."""

    def __init__(self, **kwargs: Any):
        super().__init__(**kwargs)
        self._connection: Any | None = None
        self._process: Any | None = None
        self._run_lock = Lock()

    @property
    def worker_pid(self) -> int | None:
        """Return the current worker PID for diagnostics and lifecycle tests."""
        return self._process.pid if self._process is not None else None

    def _start(self) -> None:
        if self._process is not None and self._process.is_alive():
            return
        parent, child = self._context.Pipe(duplex=True)
        process = self._context.Process(target=_persistent_worker, args=(child,), daemon=True)
        process.start()
        child.close()
        self._connection = parent
        self._process = process

    def _discard(self, stop: bool = False) -> None:
        if stop and self._process is not None and self._process.is_alive():
            self._stop(self._process)
        if self._connection is not None:
            self._connection.close()
        self._connection = None
        self._process = None

    def run(self, request: JobRequest, cancel: Event | None = None) -> Any:
        """Run one serial request, restarting the persistent worker after failure."""
        with self._run_lock:
            self._start()
            connection, process = self._connection, self._process
            assert connection is not None and process is not None
            started = time.monotonic()
            connection.send(request)
            timeout = adaptive_timeout(request, self.maximum_timeout_seconds)
            while True:
                elapsed = time.monotonic() - started
                if connection.poll(0.01):
                    try:
                        ok, payload = _receive(connection, request)
                    except EOFError:
                        process.join(0.5)
                        self._discard(stop=True)
                        self._log(request, "crashed", elapsed, f"exit code {process.exitcode}")
                        raise WorkerCrashed(f"{request.label} worker exited with code {process.exitcode}") from None
                    except WorkerFailure as error:
                        self._log(request, "error", elapsed, str(error))
                        raise
                    if ok:
                        self._log(request, "ok", elapsed)
                        return payload
                    self._log(request, "error", elapsed, payload["traceback"])
                    raise WorkerFailure(f"{payload['type']}: {payload['message']}")
                if not process.is_alive():
                    self._discard()
                    self._log(request, "crashed", elapsed, f"exit code {process.exitcode}")
                    raise WorkerCrashed(f"{request.label} worker exited with code {process.exitcode}")
                if cancel is not None and cancel.is_set():
                    self._discard(stop=True)
                    self._log(request, "cancelled", elapsed)
                    raise JobCancelled(f"{request.label} was cancelled")
                if elapsed >= timeout:
                    self._discard(stop=True)
                    self._log(request, "timeout", elapsed)
                    raise JobTimedOut(f"{request.label} exceeded {timeout:.2f}s")

    def close(self) -> None:
        """Gracefully stop the persistent worker."""
        with self._run_lock:
            if self._connection is not None and self._process is not None:
                if self._process.is_alive():
                    self._connection.send(None)
                    self._process.join(0.5)
                self._discard(stop=True)

    def __enter__(self) -> PersistentIsolatedRunner:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
