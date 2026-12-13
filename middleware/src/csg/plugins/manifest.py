"""Versioned plugin manifests: parsing, API compatibility and entry-path safety.

A plugin is a directory holding ``manifest.json`` and a Python entry module::

    {
      "manifest_version": 1,
      "plugin_id": "example.invert",
      "plugin_version": "1.2.0",
      "api_version": ">=1.0,<2",
      "entry": "plugin.py",
      "operations": {
        "invert": {
          "interaction_class": "fresh",
          "input_schema": {"type": "object", "required": ["image"],
                           "properties": {"image": {"type": "ndarray", "dtype": "uint8"}}},
          "output_schema": {"type": "ndarray", "dtype": "uint8"},
          "permissions": {"filesystem": [], "gpu": false, "subprocess": false}
        }
      }
    }

Schemas use the subset in :mod:`middleware.src.csg.plugins.schema`.
"""

from __future__ import annotations

import json
import operator
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from middleware.src.csg.plugins.errors import IncompatiblePlugin, InvalidManifest, UnknownOperation
from middleware.src.csg.plugins.permissions import Permissions
from middleware.src.csg.plugins.schema import check_schema

CSG_PLUGIN_API_VERSION = "1.0"
MANIFEST_FORMAT = 1
MANIFEST_NAME = "manifest.json"
INTERACTION_CLASSES = ("fresh", "persistent")

# The id names a directory and a module, so keep it to a safe, lowercase alphabet.
PLUGIN_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_VERSION = re.compile(r"^\d+(\.\d+){0,3}$")
_CLAUSE = re.compile(r"^(>=|<=|==|!=|>|<)?\s*(\d+(?:\.\d+){0,3})$")
_COMPARE: dict[str, Callable[[Any, Any], bool]] = {
    ">=": operator.ge,
    "<=": operator.le,
    "==": operator.eq,
    "!=": operator.ne,
    ">": operator.gt,
    "<": operator.lt,
}

_TOP_KEYS = frozenset(
    {"manifest_version", "plugin_id", "plugin_version", "api_version", "entry", "name", "description", "operations"}
)
_OPERATION_KEYS = frozenset(
    {
        "callable",
        "description",
        "interaction_class",
        "input_schema",
        "options_schema",
        "output_schema",
        "permissions",
        "timeout_seconds",
    }
)


def parse_version(text: str) -> tuple[int, ...]:
    """Parse ``1``, ``1.2`` … ``1.2.3.4`` into a tuple padded to four parts."""
    if not isinstance(text, str) or not _VERSION.match(text):
        raise ValueError(f"{text!r} is not a version like 1.2.0")
    parts = tuple(int(part) for part in text.split("."))
    return parts + (0,) * (4 - len(parts))


def version_satisfies(version: str, spec: str) -> bool:
    """Whether ``version`` meets every comma-separated clause of ``spec`` (``>=1.0,<2``)."""
    current = parse_version(version)
    for clause in spec.split(","):
        match = _CLAUSE.match(clause.strip())
        if match is None:
            raise ValueError(f"{clause.strip()!r} is not a version clause like >=1.0 or <2")
        symbol, bound = match.group(1) or "==", parse_version(match.group(2))
        if not _COMPARE[symbol](current, bound):
            return False
    return True


@dataclass(frozen=True, slots=True)
class OperationSpec:
    """One declared operation of a plugin."""

    name: str
    callable_name: str
    interaction_class: str
    input_schema: dict[str, Any]
    options_schema: dict[str, Any]
    output_schema: dict[str, Any]
    permissions: Permissions
    timeout_seconds: float | None = None
    description: str = ""


@dataclass(frozen=True, slots=True)
class PluginManifest:
    """A parsed, validated manifest bound to the directory it was loaded from."""

    plugin_id: str
    plugin_version: str
    api_version: str
    entry: str
    root: Path
    operations: MappingProxyType[str, OperationSpec]
    name: str = ""
    description: str = ""

    @property
    def entry_path(self) -> Path:
        return (self.root / self.entry).resolve()

    def is_compatible(self, host_version: str = CSG_PLUGIN_API_VERSION) -> bool:
        return version_satisfies(host_version, self.api_version)

    def require_compatible(self, host_version: str = CSG_PLUGIN_API_VERSION) -> None:
        if not self.is_compatible(host_version):
            raise IncompatiblePlugin(
                f"plugin {self.plugin_id} {self.plugin_version} needs plugin API {self.api_version}, "
                f"but this host provides {host_version}; install a release built for API {host_version}"
            )

    def operation(self, name: str) -> OperationSpec:
        spec = self.operations.get(name)
        if spec is None:
            available = ", ".join(sorted(self.operations)) or "none"
            raise UnknownOperation(f"plugin {self.plugin_id} has no operation {name!r}; it declares: {available}")
        return spec

    def permissions_snapshot(self) -> dict[str, dict[str, Any]]:
        """The declared permissions per operation, as approved by ``enable``."""
        return {name: spec.permissions.to_dict() for name, spec in sorted(self.operations.items())}


def _require(data: dict[str, Any], key: str, kind: type, where: str) -> Any:
    if key not in data:
        raise ValueError(f"{where}: missing required field {key!r}")
    if not isinstance(data[key], kind) or (isinstance(data[key], bool) and kind is not bool):
        raise ValueError(f"{where}: {key!r} must be a {kind.__name__}")
    return data[key]


def _reject_unknown(data: dict[str, Any], allowed: frozenset[str], where: str) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise ValueError(f"{where}: unknown field {unknown[0]!r}; allowed: {', '.join(sorted(allowed))}")


def _parse_operation(name: str, data: Any) -> OperationSpec:
    where = f"operations.{name}"
    if not _IDENTIFIER.match(name):
        raise ValueError(f"{where}: operation names must be identifiers (letters, digits, underscore)")
    if not isinstance(data, dict):
        raise ValueError(f"{where}: must be an object")
    _reject_unknown(data, _OPERATION_KEYS, where)
    callable_name = data.get("callable", name)
    if not isinstance(callable_name, str) or not _IDENTIFIER.match(callable_name):
        raise ValueError(f"{where}: 'callable' must name a function in the entry module")
    interaction = data.get("interaction_class", "fresh")
    if interaction not in INTERACTION_CLASSES:
        raise ValueError(f"{where}: 'interaction_class' must be one of {', '.join(INTERACTION_CLASSES)}")
    schemas = {}
    for key in ("input_schema", "options_schema", "output_schema"):
        default = {"type": "object"} if key == "options_schema" else None
        schema = data.get(key, default)
        if schema is None:
            raise ValueError(f"{where}: missing required field {key!r}")
        check_schema(schema, f"{where}.{key}")
        schemas[key] = schema
    timeout = data.get("timeout_seconds")
    if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, int | float) or timeout <= 0):
        raise ValueError(f"{where}: 'timeout_seconds' must be a positive number")
    return OperationSpec(
        name=name,
        callable_name=callable_name,
        interaction_class=interaction,
        permissions=Permissions.from_manifest(data.get("permissions"), where),
        timeout_seconds=float(timeout) if timeout is not None else None,
        description=str(data.get("description", "")),
        **schemas,
    )


def _check_entry(root: Path, entry: str) -> None:
    relative = Path(entry)
    if relative.is_absolute() or ".." in relative.parts or relative.suffix != ".py":
        raise ValueError(f"'entry' must be a relative .py path inside the plugin directory, got {entry!r}")
    resolved = (root / relative).resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise ValueError(f"'entry' {entry!r} resolves outside the plugin directory")
    if not resolved.is_file():
        raise ValueError(f"'entry' {entry!r} does not exist")


def parse_manifest(data: Any, root: Path) -> PluginManifest:
    """Validate manifest ``data`` for the plugin directory ``root``; raises ``ValueError``."""
    if not isinstance(data, dict):
        raise ValueError("the manifest must be a JSON object")
    _reject_unknown(data, _TOP_KEYS, "manifest")
    fmt = _require(data, "manifest_version", int, "manifest")
    if fmt != MANIFEST_FORMAT:
        raise ValueError(f"manifest_version {fmt} is not supported; this host reads version {MANIFEST_FORMAT}")
    plugin_id = _require(data, "plugin_id", str, "manifest")
    if not PLUGIN_ID_PATTERN.match(plugin_id):
        raise ValueError(f"plugin_id {plugin_id!r} must match {PLUGIN_ID_PATTERN.pattern}")
    version = _require(data, "plugin_version", str, "manifest")
    parse_version(version)
    api_version = _require(data, "api_version", str, "manifest")
    version_satisfies(CSG_PLUGIN_API_VERSION, api_version)
    entry = _require(data, "entry", str, "manifest")
    _check_entry(root, entry)
    operations = _require(data, "operations", dict, "manifest")
    if not operations:
        raise ValueError("manifest: 'operations' declares nothing")
    return PluginManifest(
        plugin_id=plugin_id,
        plugin_version=version,
        api_version=api_version,
        entry=entry,
        root=root,
        operations=MappingProxyType({name: _parse_operation(name, spec) for name, spec in operations.items()}),
        name=str(data.get("name", "")),
        description=str(data.get("description", "")),
    )


def load_manifest(root: str | Path) -> PluginManifest:
    """Read and validate ``<root>/manifest.json``, raising :class:`InvalidManifest`."""
    root = Path(root)
    path = root / MANIFEST_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise InvalidManifest(f"{root.name}: no {MANIFEST_NAME} in the plugin directory") from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise InvalidManifest(f"{root.name}: cannot read {MANIFEST_NAME}: {error}") from None
    try:
        return parse_manifest(data, root)
    except ValueError as error:
        raise InvalidManifest(f"{root.name}: {error}") from None
