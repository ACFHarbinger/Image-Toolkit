"""Build a starting path for a Save As file dialog from output-config fields."""

from __future__ import annotations

import os
import re


def suggested_save_as_path(
    filename: str,
    *,
    extension: str = "",
    output_dir: str | None = None,
    fallback_dir: str | None = None,
    use_counter: bool = False,
) -> str:
    """Return the starting path for a Save As file dialog.

    If *filename* is empty, return only a directory so the dialog's name
    field stays blank. If *filename* has no extension, append *extension*.
    A configured *output_dir* is used when it exists as a directory;
    otherwise *fallback_dir* is used. With a filename and no usable
    directory, the bare filename is returned so the name still pre-fills.
    When *use_counter* is true and a filename is set, the name is
    ``baseN.ext`` for the lowest unused positive integer in that directory.
    """
    name = os.path.basename((filename or "").strip())
    ext = _normalize_extension(extension)
    if name and ext and not name.lower().endswith(ext.lower()):
        name += ext

    directory = _first_existing_dir(output_dir, fallback_dir)
    if use_counter and name:
        return next_available_counter_path(directory, name, extension=ext)
    if name and directory:
        return os.path.join(directory, name)
    if name:
        return name
    return directory or ""


def next_available_counter_path(
    directory: str | None,
    filename: str,
    *,
    extension: str = "",
) -> str:
    """Return ``directory/baseN.ext`` using the lowest unused positive integer N.

    Existing names count only if they match ``^<base>(\\d+)<ext>$`` exactly,
    with case folding per ``os.path.normcase`` (platform conventions) and
    only the same extension. Leading zeros (``base03.ext``) occupy the
    integer they parse to, but the returned name is unpadded (``base3.ext``
    is not reused; the next free value is emitted as ``base4.ext``). A
    missing or unreadable directory is treated as empty, so N starts at 1.
    An empty filename yields the directory (or ``""``) with no counter.

    If *filename* already ends in a trailing integer (a previous Save As
    prefill or a persisted ``panorama19`` / ``panorama1``), that suffix is
    peeled when ``prefix1.ext`` exists in the directory, so the series
    continues as ``panorama20`` rather than ``panorama191`` or
    ``panorama110``. A stem like ``img2024`` is kept as the base unless
    ``img1.ext`` already exists, so the first counted name is ``img20241``.
    """
    if not os.path.basename((filename or "").strip()):
        return (directory or "").strip()
    base, ext = _resolve_base_and_ext(filename, extension)
    if not base:
        path = (directory or "").strip()
        return os.path.join(path, ext) if path else ext

    base = _series_base(directory, base, ext)
    taken = _taken_counters(directory, base, ext)
    n = 1
    while n in taken:
        n += 1
    counted = f"{base}{n}{ext}"
    path = (directory or "").strip()
    return os.path.join(path, counted) if path else counted


def _resolve_base_and_ext(filename: str, extension: str = "") -> tuple[str, str]:
    name = os.path.basename((filename or "").strip())
    ext = _normalize_extension(extension)
    if name and ext and not name.lower().endswith(ext.lower()):
        name += ext
    if not name:
        return "", ext
    if ext and name.lower().endswith(ext.lower()):
        return name[: -len(ext)], name[-len(ext) :]
    found_base, found_ext = os.path.splitext(name)
    return found_base, found_ext


def _series_base(directory: str | None, stem: str, ext: str) -> str:
    """Peel a trailing counter from *stem* when it already belongs to a series.

    ``prefix1.ext`` is the signal that *prefix* is an in-use counter series
    started at 1, which is how this helper always names the first file.
    Without that file, a stem that merely ends in digits (``img2024``,
    ``v2``) is left intact.
    """
    match = re.fullmatch(r"(.*?)(\d+)", stem)
    if not match or not match.group(1):
        return stem
    prefix = match.group(1)
    if 1 in _taken_counters(directory, prefix, ext):
        return prefix
    return stem


def _taken_counters(directory: str | None, base: str, ext: str) -> set[int]:
    path = (directory or "").strip()
    if not path or not os.path.isdir(path):
        return set()
    try:
        entries = os.listdir(path)
    except OSError:
        return set()

    pattern = re.compile(r"^" + re.escape(os.path.normcase(base)) + r"(\d+)" + re.escape(os.path.normcase(ext)) + r"$")
    taken: set[int] = set()
    for entry in entries:
        match = pattern.match(os.path.normcase(entry))
        if not match:
            continue
        value = int(match.group(1))
        if value > 0:
            taken.add(value)
    return taken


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


__all__ = ["next_available_counter_path", "suggested_save_as_path"]
