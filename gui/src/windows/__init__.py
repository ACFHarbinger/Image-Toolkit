"""Top-level window classes — lazily re-exported (issue #530, D9).

Importing this package must stay cheap: it must NOT eagerly import every
window submodule (that pulls ``MainWindow`` and the world at package-import
time — half of the import-graph collapse in report §1 finding 5).
Submodules load on first attribute access via PEP 562 ``__getattr__``; the
public surface is unchanged. Guarded by
``middleware/validation/check_init_boundaries.py`` (fails CI on any eager
submodule import added here).
"""

import importlib

# Launcher override for IMAGE_TOOLKIT_CLASSIC_SHELL. Kept on this Qt-free
# facade so middleware.src.app can force the classic shell without importing
# gui.src.windows.main._runtime_shell (that module imports PySide6).
_classic_shell_forced = False


def force_classic_shell(forced: bool = True) -> None:
    """Remember that the process must stay on the classic tabbed shell."""
    global _classic_shell_forced
    _classic_shell_forced = forced


def classic_shell_forced() -> bool:
    return _classic_shell_forced


_LAZY_EXPORTS = {
    "LoginWindow": ".authentication",
    "CloudComputeWindow": ".cloud",
    "DragPreviewWindow": ".drag_preview_window",
    "ImageCompareWindow": ".image_compare_window",
    "ImagePreviewWindow": ".image_preview_window",
    "LogBackend": ".logging",
    "LogWindow": ".logging",
    "MainWindow": ".main",
    "show_main_status": ".main",
    "show_tray_notification": ".main",
    "MetadataEditorWindow": ".metadata",
    "SettingsBackend": ".settings",
    "SettingsWindow": ".settings",
    "SlideshowBackend": ".slideshow_backend",
    "SlideshowQueueWindow": ".slideshow_window",
}

__all__ = [
    "CloudComputeWindow",
    "DragPreviewWindow",
    "MetadataEditorWindow",
    "ImageCompareWindow",
    "ImagePreviewWindow",
    "SlideshowBackend",
    "SlideshowQueueWindow",
    "LogBackend",
    "LogWindow",
    "SettingsBackend",
    "SettingsWindow",
    "LoginWindow",
    "MainWindow",
]


def __getattr__(name):
    if name in _LAZY_EXPORTS:
        module = importlib.import_module(_LAZY_EXPORTS[name], __name__)
        value = getattr(module, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
