"""Build a starting path for a Save As file dialog from output-config fields."""

from __future__ import annotations

import os


def suggested_save_as_path(
    filename: str,
    *,
    extension: str = "",
    output_dir: str | None = None,
    fallback_dir: str | None = None,
) -> str:
    """Return the starting path for a Save As file dialog.

    If *filename* is empty, return only a directory so the dialog's name
    field stays blank. If *filename* has no extension, append *extension*.
    A configured *output_dir* is used when it exists as a directory;
    otherwise *fallback_dir* is used. With a filename and no usable
    directory, the bare filename is returned so the name still pre-fills.
    """
    name = os.path.basename((filename or "").strip())
    ext = _normalize_extension(extension)
    if name and ext and not name.lower().endswith(ext.lower()):
        name += ext

    directory = _first_existing_dir(output_dir, fallback_dir)
    if name and directory:
        return os.path.join(directory, name)
    if name:
        return name
    return directory or ""


def _normalize_extension(extension: str) -> str:
    ext = (extension or "").strip()
    if not ext:
        return ""
    return ext if ext.startswith(".") else f".{ext}"


def _first_existing_dir(*candidates: str | None) -> str:
    for raw in candidates:
        path = (raw or "").strip()
        if path and os.path.isdir(path):
            return path
    return ""


__all__ = ["suggested_save_as_path"]
