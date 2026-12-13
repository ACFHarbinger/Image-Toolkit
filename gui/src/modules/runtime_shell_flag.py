"""gui/src/modules/runtime_shell_flag.py
====================================
Feature flag for the experimental rail/ribbon runtime shell (#536).
"""

from __future__ import annotations

from gui.src.preferences import PreferenceStore, PrefKeys


def runtime_shell_enabled(preference_store: PreferenceStore | None = None) -> bool:
    """Return whether this account enables the experimental runtime shell."""
    # Imported lazily: gui.src.windows pulls the package facade, and this
    # module is imported while that package is still loading.
    from gui.src.windows import classic_shell_forced

    if classic_shell_forced():
        return False
    store = preference_store or PreferenceStore.instance()
    return bool(store.get(PrefKeys.EXPERIMENTAL_RUNTIME_SHELL))


__all__ = [
    "runtime_shell_enabled",
]
