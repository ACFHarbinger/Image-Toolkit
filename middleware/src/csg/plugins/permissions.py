"""Permission declarations for plugin operations."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

_KEYS = frozenset({"filesystem", "gpu", "subprocess"})


@dataclass(frozen=True, slots=True)
class Permissions:
    """What an operation may touch beyond computing on its inputs.

    ``filesystem`` lists the directories the operation may write to; ``gpu``
    and ``subprocess`` are on/off. There is no network permission: plugins run
    offline.
    """

    filesystem: tuple[str, ...] = ()
    gpu: bool = False
    subprocess: bool = False

    @classmethod
    def from_manifest(cls, data: Any, where: str) -> Permissions:
        """Parse a manifest ``permissions`` object, raising ``ValueError`` on bad input."""
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError(f"{where}: 'permissions' must be an object")
        unknown = set(data) - _KEYS
        if unknown:
            raise ValueError(
                f"{where}: unknown permission {sorted(unknown)[0]!r}; declare only {', '.join(sorted(_KEYS))}"
            )
        paths = data.get("filesystem", [])
        if not isinstance(paths, list) or not all(isinstance(path, str) and path for path in paths):
            raise ValueError(f"{where}: 'filesystem' must be a list of directory paths")
        for path in paths:
            if not os.path.isabs(os.path.expanduser(path)):
                raise ValueError(f"{where}: filesystem path {path!r} must be absolute or start with ~")
        for flag in ("gpu", "subprocess"):
            if not isinstance(data.get(flag, False), bool):
                raise ValueError(f"{where}: {flag!r} must be true or false")
        return cls(tuple(paths), data.get("gpu", False), data.get("subprocess", False))

    def to_dict(self) -> dict[str, Any]:
        return {"filesystem": list(self.filesystem), "gpu": self.gpu, "subprocess": self.subprocess}

    def resolved_filesystem(self) -> tuple[str, ...]:
        """Declared directories with ``~`` expanded and symlinks resolved."""
        return tuple(os.path.realpath(os.path.expanduser(path)) for path in self.filesystem)

    def summary(self, paths: bool = True) -> str:
        """One-line description; ``paths=False`` counts directories instead of naming them."""
        parts = [name for name in ("gpu", "subprocess") if getattr(self, name)]
        if paths:
            parts.extend(f"write {path}" for path in self.filesystem)
        elif self.filesystem:
            parts.append(f"write {len(self.filesystem)} director{'y' if len(self.filesystem) == 1 else 'ies'}")
        return ", ".join(parts) or "none"
