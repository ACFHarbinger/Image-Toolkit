"""Persisted per-plugin lifecycle state (enabled, approvals, quarantine)."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from threading import Lock
from typing import Any

from middleware.src.csg.plugins.errors import PluginStateError

STATE_FORMAT = 1
STATE_FILE_NAME = "plugins.json"


@dataclass(slots=True)
class PluginState:
    """What the user decided about one plugin, plus its crash record.

    ``approved_permissions`` is the per-operation permission snapshot taken by
    ``enable``; a manifest whose declarations differ needs approval again.
    Quarantine and failure counts belong to one plugin version, so installing
    another version starts clean.
    """

    enabled: bool = False
    approved_permissions: dict[str, dict[str, Any]] | None = None
    quarantined_version: str | None = None
    quarantine_reason: str | None = None
    failure_version: str | None = None
    consecutive_failures: int = 0

    def failures_for(self, version: str) -> int:
        return self.consecutive_failures if self.failure_version == version else 0

    def is_quarantined(self, version: str) -> bool:
        return self.quarantined_version == version

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PluginState:
        known = {item.name for item in fields(cls)}
        return cls(**{key: value for key, value in data.items() if key in known})


class StateStore:
    """JSON state file updated by atomic replace, re-read before every change.

    Re-reading lets the CLI and a running app share the file; the last writer
    wins on a true race, which only affects counters.
    """

    def __init__(self, path: Path):
        self.path = path
        self._lock = Lock()

    def _read(self) -> dict[str, PluginState]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise PluginStateError(
                f"cannot read plugin state {self.path}: {error}; delete the file to reset "
                "(every plugin becomes disabled and quarantine records are lost)"
            ) from None
        plugins = data.get("plugins") if isinstance(data, dict) else None
        if not isinstance(plugins, dict):
            raise PluginStateError(f"plugin state {self.path} has no 'plugins' object; delete the file to reset")
        return {plugin_id: PluginState.from_dict(entry) for plugin_id, entry in plugins.items()}

    def _write(self, states: dict[str, PluginState]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "format": STATE_FORMAT,
            "plugins": {plugin_id: asdict(state) for plugin_id, state in sorted(states.items())},
        }
        handle, temporary = tempfile.mkstemp(prefix=".plugins-", suffix=".json", dir=self.path.parent)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, indent=2, sort_keys=True)
                stream.write("\n")
            os.replace(temporary, self.path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def all(self) -> dict[str, PluginState]:
        with self._lock:
            return self._read()

    def get(self, plugin_id: str) -> PluginState:
        return self.all().get(plugin_id) or PluginState()

    def update(self, plugin_id: str, change: Callable[[PluginState], None]) -> PluginState:
        """Apply ``change`` to the stored state of ``plugin_id`` and persist it."""
        with self._lock:
            states = self._read()
            state = states.setdefault(plugin_id, PluginState())
            change(state)
            self._write(states)
            return state
