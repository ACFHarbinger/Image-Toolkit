"""Plugin errors. Each one is raised before a worker starts and says how to fix it."""

from __future__ import annotations


class PluginError(RuntimeError):
    """Base class for plugin registry errors."""


class InvalidManifest(PluginError):
    """The manifest is missing, unreadable or does not follow the manifest format."""


class IncompatiblePlugin(PluginError):
    """The plugin targets a plugin API version this host does not provide."""


class PluginNotFound(PluginError):
    """No plugin with that id is installed in the plugins directory."""


class UnknownOperation(PluginError):
    """The plugin does not declare the requested operation."""


class PluginDisabled(PluginError):
    """The plugin is installed but not enabled."""


class PluginQuarantined(PluginError):
    """The plugin crashed or timed out too often and is blocked until released."""


class PermissionApprovalRequired(PluginError):
    """The plugin declares permissions that differ from the ones last approved."""


class PluginStateError(PluginError):
    """The persisted plugin state cannot be read."""
