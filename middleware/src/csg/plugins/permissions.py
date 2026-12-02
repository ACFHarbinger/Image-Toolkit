"""Permission declarations for plugin operations and their best-effort enforcement."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from middleware.src.csg.execution import PluginTarget

_KEYS = frozenset({"filesystem", "gpu", "subprocess"})

ENFORCEMENT = (
    "best-effort: plugin workers block network, undeclared subprocesses and writes outside "
    "declared directories through Python audit hooks; native code and ctypes can bypass them"
)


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


_NETWORK_EVENTS = frozenset(
    {
        "socket.bind",
        "socket.connect",
        "socket.getaddrinfo",
        "socket.gethostbyaddr",
        "socket.gethostbyname",
        "socket.getnameinfo",
        "socket.sendmsg",
        "socket.sendto",
    }
)
_SUBPROCESS_EVENTS = frozenset(
    {"os.exec", "os.fork", "os.forkpty", "os.posix_spawn", "os.spawn", "os.startfile", "os.system", "subprocess.Popen"}
)
# Event -> (path argument index, dir_fd argument index or None) for each path it modifies.
_WRITE_EVENTS: dict[str, tuple[tuple[int, int | None], ...]] = {
    "os.chflags": ((0, None),),
    "os.chmod": ((0, 2),),
    "os.chown": ((0, 3),),
    "os.lchflags": ((0, None),),
    "os.link": ((1, 3),),
    "os.mkdir": ((0, 2),),
    "os.remove": ((0, 1),),
    "os.removexattr": ((0, None),),
    "os.rename": ((0, 2), (1, 3)),
    "os.rmdir": ((0, 1),),
    "os.setxattr": ((0, None),),
    "os.symlink": ((1, 2),),
    "os.truncate": ((0, None),),
    "os.utime": ((0, 3),),
    "shutil.rmtree": ((0, 1),),
}
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC

_GUARDED: PluginTarget | None = None


def _resolve(path: Any, dir_fd: Any) -> str | None:
    """Absolute real path an event targets, or ``None`` when it cannot be determined."""
    try:
        name = os.fsdecode(path)
    except TypeError:
        return None
    if not os.path.isabs(name):
        if dir_fd is None or dir_fd == -1:
            base = os.getcwd()
        else:
            try:
                base = os.readlink(f"/proc/self/fd/{dir_fd}")
            except OSError:
                return None
        name = os.path.join(base, name)
    return os.path.realpath(name)


class _Guard:
    def __init__(self, target: PluginTarget):
        self.plugin_id = target.plugin_id
        self.roots = target.filesystem
        self.subprocess = target.subprocess
        self.host_pid = os.getppid()
        self.checks: dict[str, Callable[[tuple[Any, ...]], None]] = {
            "open": self._open,
            "os.kill": self._kill,
            "os.killpg": self._killpg,
        }

    def deny(self, what: str) -> None:
        raise PermissionError(f"plugin {self.plugin_id} may not {what}; declare it in the plugin manifest")

    def _writable(self, path: Any, dir_fd: Any) -> None:
        if isinstance(path, int):
            return  # an already-open descriptor passed the check when it was opened
        resolved = _resolve(path, dir_fd)
        if resolved is None or not any(resolved == root or resolved.startswith(root + os.sep) for root in self.roots):
            self.deny(f"write to {os.fsdecode(path) if resolved is None else resolved}")

    def _open(self, args: tuple[Any, ...]) -> None:
        path, mode, flags = args
        writes = flags & _WRITE_FLAGS if isinstance(flags, int) and flags >= 0 else False
        if writes or (isinstance(mode, str) and any(char in mode for char in "wax+")):
            self._writable(path, None)

    def _kill(self, args: tuple[Any, ...]) -> None:
        pid = args[0]
        if pid != os.getpid() and (pid <= 0 or pid == self.host_pid or not self.subprocess):
            self.deny(f"signal process {pid}")

    def _killpg(self, args: tuple[Any, ...]) -> None:
        if not self.subprocess or args[0] in (0, os.getpgrp()):
            self.deny(f"signal process group {args[0]}")

    def __call__(self, event: str, args: tuple[Any, ...]) -> None:
        if event in _NETWORK_EVENTS:
            raise PermissionError(f"plugin {self.plugin_id} runs offline; network access is blocked")
        if event in _SUBPROCESS_EVENTS and not self.subprocess:
            self.deny("start processes")
        for path_index, fd_index in _WRITE_EVENTS.get(event, ()):
            self._writable(args[path_index], None if fd_index is None else args[fd_index])
        check = self.checks.get(event)
        if check is not None:
            check(args)


def install_guard(target: PluginTarget) -> None:
    """Apply ``target``'s permissions to this worker process; call before importing plugin code.

    Audit hooks cannot be removed, so a guarded worker serves one target only.
    """
    global _GUARDED
    if _GUARDED is not None:
        if target != _GUARDED:
            raise RuntimeError(f"worker is already guarded for {_GUARDED.plugin_id}")
        return
    if not target.gpu:
        for name in ("CUDA_VISIBLE_DEVICES", "HIP_VISIBLE_DEVICES"):
            os.environ[name] = ""
    sys.addaudithook(_Guard(target))
    _GUARDED = target
