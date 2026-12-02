"""Registry of locally installed plugin operations, run behind the isolated worker boundary.

Plugins are found only in one explicit directory (no entry points, no
network). Every refusal (unknown or incompatible plugin, disabled,
quarantined, unapproved permissions, schema-invalid input) is raised before a
worker process starts. Plugin code is imported only inside worker processes.
"""

from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Lock
from typing import Any

from middleware.src.csg.execution import (
    DEFAULT_DIAGNOSTIC_MAX_AGE_DAYS,
    DEFAULT_DIAGNOSTIC_MAX_BYTES,
    IsolatedRunner,
    JobRequest,
    JobTimedOut,
    PersistentIsolatedRunner,
    PluginTarget,
    WorkerCrashed,
    append_diagnostic,
    default_diagnostics_path,
    plain_result,
)
from middleware.src.csg.plugins.errors import (
    InvalidManifest,
    PermissionApprovalRequired,
    PluginDisabled,
    PluginError,
    PluginNotFound,
    PluginQuarantined,
)
from middleware.src.csg.plugins.manifest import (
    CSG_PLUGIN_API_VERSION,
    MANIFEST_NAME,
    PLUGIN_ID_PATTERN,
    OperationSpec,
    PluginManifest,
    load_manifest,
    parse_version,
)
from middleware.src.csg.plugins.permissions import ENFORCEMENT
from middleware.src.csg.plugins.schema import SchemaValidationError, validate
from middleware.src.csg.plugins.state import STATE_FILE_NAME, PluginState, StateStore

DEFAULT_QUARANTINE_THRESHOLD = 3
CLI = "python -m middleware.src.csg.plugins"


class OutputSchemaError(SchemaValidationError):
    """A plugin returned a result that does not match its declared output schema."""


def default_plugins_dir() -> Path:
    """The only place plugins are discovered: ``$XDG_DATA_HOME/cel-shaded-generator/plugins``."""
    data_root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return data_root / "cel-shaded-generator" / "plugins"


@dataclass(frozen=True, slots=True)
class PluginRecord:
    """A plugin directory found on disk, with its manifest or the reason it is unusable."""

    plugin_id: str
    root: Path
    manifest: PluginManifest | None = None
    problem: str | None = None


class PluginRegistry:
    """Discover, manage and run third-party plugin operations."""

    def __init__(
        self,
        plugins_dir: str | Path | None = None,
        state_dir: str | Path | None = None,
        diagnostics_enabled: bool = True,
        quarantine_threshold: int = DEFAULT_QUARANTINE_THRESHOLD,
        maximum_timeout_seconds: float = 300,
    ):
        if quarantine_threshold < 1:
            raise ValueError("quarantine_threshold must be at least 1")
        self.plugins_dir = Path(plugins_dir) if plugins_dir else default_plugins_dir()
        state_dir = Path(state_dir) if state_dir else default_diagnostics_path().parent
        self.diagnostics_path = state_dir / "diagnostics.jsonl" if diagnostics_enabled else None
        self.quarantine_threshold = quarantine_threshold
        self.maximum_timeout_seconds = maximum_timeout_seconds
        self.state = StateStore(state_dir / STATE_FILE_NAME)
        self._runner_options: dict[str, Any] = {
            "maximum_timeout_seconds": maximum_timeout_seconds,
            "diagnostics_path": self.diagnostics_path,
            "diagnostics_enabled": diagnostics_enabled,
        }
        self._fresh = IsolatedRunner(**self._runner_options)
        self._persistent: dict[tuple[str, str, str], PersistentIsolatedRunner] = {}
        self._lock = Lock()

    # --- discovery ---------------------------------------------------------

    def discover(self) -> dict[str, PluginRecord]:
        """Scan the plugins directory; broken plugins are reported, not raised."""
        if not self.plugins_dir.is_dir():
            return {}
        records = {}
        for root in sorted(self.plugins_dir.iterdir()):
            if root.name.startswith(".") or not (root / MANIFEST_NAME).is_file():
                continue
            records[root.name] = self._record(root)
        return records

    def _record(self, root: Path) -> PluginRecord:
        try:
            manifest = load_manifest(root)
        except InvalidManifest as error:
            return PluginRecord(root.name, root, problem=str(error))
        if manifest.plugin_id != root.name:
            return PluginRecord(
                root.name,
                root,
                problem=f"{root.name}: directory name differs from plugin_id {manifest.plugin_id!r}; "
                f"rename the directory to {manifest.plugin_id}",
            )
        return PluginRecord(root.name, root, manifest)

    def manifest(self, plugin_id: str) -> PluginManifest:
        """Load the installed manifest of ``plugin_id`` or raise an actionable error."""
        root = self.plugins_dir / plugin_id
        if not PLUGIN_ID_PATTERN.match(plugin_id) or not (root / MANIFEST_NAME).is_file():
            installed = ", ".join(self.discover()) or "none"
            raise PluginNotFound(
                f"no plugin {plugin_id!r} in {self.plugins_dir} (installed: {installed}); "
                f"install it with `{CLI} install <directory>`"
            )
        record = self._record(root)
        if record.manifest is None:
            raise InvalidManifest(record.problem)
        return record.manifest

    # --- listing -----------------------------------------------------------

    def _status(self, manifest: PluginManifest, state: PluginState) -> tuple[str, str | None]:
        if not manifest.is_compatible():
            return "incompatible", f"needs plugin API {manifest.api_version}, host has {CSG_PLUGIN_API_VERSION}"
        if state.is_quarantined(manifest.plugin_version):
            return "quarantined", state.quarantine_reason
        if not state.enabled:
            return "disabled", None
        if state.approved_permissions != manifest.permissions_snapshot():
            return "needs-approval", "declared permissions changed since the plugin was enabled"
        return "enabled", None

    def describe(self) -> list[dict[str, Any]]:
        """Every installed plugin with its status, operations and declared permissions."""
        states = self.state.all()
        listing = []
        for plugin_id, record in self.discover().items():
            entry: dict[str, Any] = {"plugin_id": plugin_id, "path": str(record.root), "enforcement": ENFORCEMENT}
            if record.manifest is None:
                listing.append({**entry, "status": "invalid", "reason": record.problem, "operations": []})
                continue
            manifest = record.manifest
            state = states.get(plugin_id) or PluginState()
            status, reason = self._status(manifest, state)
            listing.append(
                {
                    **entry,
                    "name": manifest.name or plugin_id,
                    "version": manifest.plugin_version,
                    "api_version": manifest.api_version,
                    "status": status,
                    "reason": reason,
                    "consecutive_failures": state.failures_for(manifest.plugin_version),
                    "operations": [
                        {
                            "name": spec.name,
                            "interaction_class": spec.interaction_class,
                            "timeout_seconds": spec.timeout_seconds,
                            "permissions": spec.permissions.to_dict(),
                            "description": spec.description,
                        }
                        for spec in manifest.operations.values()
                    ],
                }
            )
        return listing

    # --- lifecycle ---------------------------------------------------------

    def _transition(self, plugin_id: str, version: str, transition: str, detail: str | None = None) -> None:
        """Log a lifecycle change next to the job records; metadata only, no paths."""
        if self.diagnostics_path is None:
            return
        record = {
            "event": "plugin_state",
            "plugin_id": plugin_id,
            "plugin_version": version,
            "transition": transition,
            "detail": detail,
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        append_diagnostic(self.diagnostics_path, record, DEFAULT_DIAGNOSTIC_MAX_BYTES, DEFAULT_DIAGNOSTIC_MAX_AGE_DAYS)

    def install(self, source: str | Path, force: bool = False) -> PluginManifest:
        """Copy a plugin directory into the plugins directory, upgrading an older version.

        Installing does not enable the plugin. An upgrade keeps it enabled only
        while its declared permissions stay the same as the approved ones.
        ``force`` allows reinstalling the same version or downgrading.
        """
        source = Path(source).resolve()
        incoming = load_manifest(source)
        incoming.require_compatible()
        target = self.plugins_dir / incoming.plugin_id
        if source == target.resolve():
            raise PluginError(f"{source} is already the installed copy of {incoming.plugin_id}")
        previous = self._record(target).manifest if (target / MANIFEST_NAME).is_file() else None
        transition = "installed"
        if previous is not None:
            old, new = parse_version(previous.plugin_version), parse_version(incoming.plugin_version)
            transition = "upgraded" if new > old else "reinstalled" if new == old else "downgraded"
            if new <= old and not force:
                raise PluginError(
                    f"{incoming.plugin_id} {previous.plugin_version} is installed and {incoming.plugin_version} "
                    f"is not newer; bump plugin_version, or pass force to {transition[:-1]}"
                )
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        staging = self.plugins_dir / f".{incoming.plugin_id}.staging-{os.getpid()}"
        retired = self.plugins_dir / f".{incoming.plugin_id}.retired-{os.getpid()}"
        shutil.rmtree(staging, ignore_errors=True)
        shutil.copytree(source, staging, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        try:
            load_manifest(staging)  # the copy must still be self-contained
            if target.exists():
                os.replace(target, retired)
            try:
                os.replace(staging, target)
            except OSError:
                if retired.exists():
                    os.replace(retired, target)
                raise
        finally:
            shutil.rmtree(staging, ignore_errors=True)
            shutil.rmtree(retired, ignore_errors=True)
        self._close_runners(incoming.plugin_id)
        detail = f"from {previous.plugin_version}" if previous else None
        self._transition(incoming.plugin_id, incoming.plugin_version, transition, detail)
        return self.manifest(incoming.plugin_id)

    def enable(self, plugin_id: str) -> PluginManifest:
        """Enable a plugin and approve the permissions it declares now."""
        manifest = self.manifest(plugin_id)
        manifest.require_compatible()
        snapshot = manifest.permissions_snapshot()

        def change(state: PluginState) -> None:
            state.enabled = True
            state.approved_permissions = snapshot

        self.state.update(plugin_id, change)
        approved = "; ".join(
            f"{spec.name}: {spec.permissions.summary(paths=False)}" for spec in manifest.operations.values()
        )
        self._transition(plugin_id, manifest.plugin_version, "enabled", f"approved {approved}")
        return manifest

    def disable(self, plugin_id: str) -> None:
        """Disable a plugin and stop its persistent workers."""
        manifest = self.manifest(plugin_id)

        def change(state: PluginState) -> None:
            state.enabled = False

        self.state.update(plugin_id, change)
        self._close_runners(plugin_id)
        self._transition(plugin_id, manifest.plugin_version, "disabled")

    def unquarantine(self, plugin_id: str) -> None:
        """Release a quarantined plugin and reset its failure count."""
        manifest = self.manifest(plugin_id)

        def change(state: PluginState) -> None:
            state.quarantined_version = None
            state.quarantine_reason = None
            state.failure_version = None
            state.consecutive_failures = 0

        self.state.update(plugin_id, change)
        self._transition(plugin_id, manifest.plugin_version, "unquarantined")

    # --- running -----------------------------------------------------------

    def prepare(
        self,
        plugin_id: str,
        operation: str,
        inputs: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> tuple[JobRequest, OperationSpec]:
        """Run every pre-launch check and build the worker request."""
        manifest = self.manifest(plugin_id)
        manifest.require_compatible()
        spec = manifest.operation(operation)
        state = self.state.get(plugin_id)
        if state.is_quarantined(manifest.plugin_version):
            raise PluginQuarantined(
                f"plugin {plugin_id} {manifest.plugin_version} is quarantined ({state.quarantine_reason}); "
                f"upgrade it or run `{CLI} unquarantine {plugin_id}` to try again"
            )
        if not state.enabled:
            raise PluginDisabled(
                f"plugin {plugin_id} is not enabled; review it with `{CLI} list` and run `{CLI} enable {plugin_id}`"
            )
        if state.approved_permissions != manifest.permissions_snapshot():
            raise PermissionApprovalRequired(
                f"plugin {plugin_id} {manifest.plugin_version} declares permissions that were not approved "
                f"({spec.name}: {spec.permissions.summary()}); review them with `{CLI} list` "
                f"and run `{CLI} enable {plugin_id}` to approve"
            )
        inputs, options = dict(inputs or {}), dict(options or {})
        validate(inputs, spec.input_schema, "inputs")
        validate(options, spec.options_schema, "options")
        # A loose schema such as {"type": "object"} accepts anything, so hold
        # the request side to the same plain-data allow-list as the replies.
        try:
            inputs = plain_result(inputs, "inputs contain")
            options = plain_result(options, "options contain")
        except TypeError as error:
            raise SchemaValidationError(f"{error}; only plain data crosses the worker boundary") from None
        target = PluginTarget(
            plugin_id=plugin_id,
            plugin_version=manifest.plugin_version,
            root=str(manifest.root.resolve()),
            entry=str(manifest.entry_path),
            callable_name=spec.callable_name,
            timeout_seconds=spec.timeout_seconds,
            filesystem=spec.permissions.resolved_filesystem(),
            gpu=spec.permissions.gpu,
            subprocess=spec.permissions.subprocess,
        )
        return JobRequest(operation, inputs, options, plugin=target), spec

    def _runner(self, request: JobRequest, spec: OperationSpec) -> IsolatedRunner:
        if spec.interaction_class == "fresh":
            return self._fresh
        target = request.plugin
        assert target is not None
        key = (target.plugin_id, target.plugin_version, spec.name)
        with self._lock:
            stale = [other for other in self._persistent if other[0] == key[0] and other[1] != key[1]]
            for other in stale:
                self._persistent.pop(other).close()
            runner = self._persistent.get(key)
            if runner is None:
                runner = self._persistent[key] = PersistentIsolatedRunner(**self._runner_options)
            return runner

    def run(
        self,
        plugin_id: str,
        operation: str,
        inputs: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
        cancel: Event | None = None,
    ) -> Any:
        """Validate, then run one plugin operation in an isolated worker."""
        request, spec = self.prepare(plugin_id, operation, inputs, options)
        try:
            result = self._runner(request, spec).run(request, cancel)
        except (WorkerCrashed, JobTimedOut) as error:
            self._record_failure(request, error)
            raise
        self._record_success(request)
        try:
            validate(result, spec.output_schema, "result")
        except SchemaValidationError as error:
            raise OutputSchemaError(f"plugin {plugin_id} returned an invalid result: {error}") from None
        return result

    def _record_failure(self, request: JobRequest, error: Exception) -> None:
        target = request.plugin
        assert target is not None
        version = target.plugin_version
        quarantined = False

        def change(state: PluginState) -> None:
            nonlocal quarantined
            state.consecutive_failures = state.failures_for(version) + 1
            state.failure_version = version
            if state.consecutive_failures >= self.quarantine_threshold and not state.is_quarantined(version):
                state.quarantined_version = version
                state.quarantine_reason = (
                    f"{state.consecutive_failures} consecutive crashes or timeouts, "
                    f"last in {request.operation}: {type(error).__name__}"
                )
                quarantined = True

        state = self.state.update(target.plugin_id, change)
        if quarantined:
            self._close_runners(target.plugin_id)
            self._transition(target.plugin_id, version, "quarantined", state.quarantine_reason)

    def _record_success(self, request: JobRequest) -> None:
        target = request.plugin
        assert target is not None
        if self.state.get(target.plugin_id).failures_for(target.plugin_version):

            def change(state: PluginState) -> None:
                state.consecutive_failures = 0

            self.state.update(target.plugin_id, change)

    def _close_runners(self, plugin_id: str) -> None:
        with self._lock:
            keys = [key for key in self._persistent if key[0] == plugin_id]
            runners = [self._persistent.pop(key) for key in keys]
        for runner in runners:
            runner.close()

    def close(self) -> None:
        """Stop every persistent plugin worker."""
        with self._lock:
            runners = list(self._persistent.values())
            self._persistent.clear()
        for runner in runners:
            runner.close()

    def __enter__(self) -> PluginRegistry:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
