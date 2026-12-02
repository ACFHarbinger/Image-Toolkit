"""Versioned, crash-isolated third-party plugin operations (#1055).

Plugins live only in an explicit local directory (see
:func:`default_plugins_dir`), are imported only inside worker processes, and
exchange plain data and numpy arrays with the host. Manage them with
``python -m middleware.src.csg.plugins list|install|enable|disable|unquarantine``.
"""

from middleware.src.csg.plugins.errors import (
    IncompatiblePlugin,
    InvalidManifest,
    PermissionApprovalRequired,
    PluginDisabled,
    PluginError,
    PluginNotFound,
    PluginQuarantined,
    PluginStateError,
    UnknownOperation,
)
from middleware.src.csg.plugins.manifest import (
    CSG_PLUGIN_API_VERSION,
    OperationSpec,
    PluginManifest,
    load_manifest,
)
from middleware.src.csg.plugins.permissions import Permissions
from middleware.src.csg.plugins.registry import (
    DEFAULT_QUARANTINE_THRESHOLD,
    OutputSchemaError,
    PluginRegistry,
    default_plugins_dir,
)
from middleware.src.csg.plugins.schema import SchemaValidationError

__all__ = [
    "CSG_PLUGIN_API_VERSION",
    "DEFAULT_QUARANTINE_THRESHOLD",
    "IncompatiblePlugin",
    "InvalidManifest",
    "OperationSpec",
    "OutputSchemaError",
    "PermissionApprovalRequired",
    "Permissions",
    "PluginDisabled",
    "PluginError",
    "PluginManifest",
    "PluginNotFound",
    "PluginQuarantined",
    "PluginRegistry",
    "PluginStateError",
    "SchemaValidationError",
    "UnknownOperation",
    "default_plugins_dir",
    "load_manifest",
]
