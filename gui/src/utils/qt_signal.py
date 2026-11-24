"""Safe Qt signal helpers."""

from __future__ import annotations

import warnings
from collections.abc import Callable
from typing import Any


def safe_disconnect(signal: Any, slot: Callable[..., Any] | None = None) -> bool:
    """Disconnect *slot* (or every slot) from *signal*.

    PySide emits a ``RuntimeWarning`` and may raise ``TypeError`` or
    ``RuntimeError`` when the connection is missing. Those are ignored.
    Returns True when disconnect completed without error.
    """
    if signal is None:
        return False
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Failed to disconnect", category=RuntimeWarning)
        try:
            if slot is None:
                signal.disconnect()
            else:
                signal.disconnect(slot)
            return True
        except (TypeError, RuntimeError):
            return False


def on_thread_finished(thread: Any, *, discard: Callable[[Any], None] | None = None) -> Callable[..., None]:
    """Return a ``finished`` slot that tears down *thread*, ignoring the payload.

    Workers emit ``finished(object)`` with a result (often a path string).
    That payload is the slot's first positional argument, so a default
    ``t=thread`` parameter would be overwritten and ``t.deleteLater()``
    would be called on the string.
    """

    def _cleanup(*_payload: object) -> None:
        if discard is not None:
            discard(thread)
        if thread is not None and hasattr(thread, "deleteLater"):
            thread.deleteLater()

    return _cleanup


__all__ = ["on_thread_finished", "safe_disconnect"]
