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

    If *filename* already ends in a trailing integer (the user typed
    ``panorama1.png`` / ``panorama2.png`` / ``panorama19.png``, a previous
    Save As prefill, or a persisted name), that full integer is stripped
    to get the series stem — never kept as part of the prefix, or
    ``panorama1`` plus 10 would become ``panorama110`` and ``panorama2``
    plus X would become ``panorama2X``. The suffix is kept as-is only
    when it is already the lowest free counter for that stem (so
    ``panorama1`` in an empty directory stays ``panorama1.png`` instead of
    becoming ``panorama11.png``). Existing files matching
    ``^prefix(\\d+)<ext>$`` supply the taken numbers; the next name is
    the lowest unused positive integer, so typed ``panorama19.png``
    becomes ``panorama20`` when 1–19 exist, or ``panorama1`` when only
    11–19 exist. A 4+ digit literal like ``img2024`` is kept as the base
    unless an ``img`` series is already in the folder, so the first
    counted name is ``img20241``.
    """
    if not os.path.basename((filename or "").strip()):
        return (directory or "").strip()
    base, ext = _resolve_base_and_ext(filename, extension)
    if not base:
        path = (directory or "").strip()
        return os.path.join(path, ext) if path else ext

    prefix, trailing = _split_trailing_counter(base)
    # The tab may already be showing the resolved name (panorama1.png).
    # If that name is still the next free counter, do not append again.
    if (
        prefix is not None
        and trailing is not None
        and trailing == _lowest_free(_taken_counters(directory, prefix, ext))
    ):
        return _counted_path(directory, f"{base}{ext}")

    base = _series_base(directory, base, ext)
    n = _lowest_free(_taken_counters(directory, base, ext))
    return _counted_path(directory, f"{base}{n}{ext}")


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


def _split_trailing_counter(stem: str) -> tuple[str, int] | tuple[None, None]:
    match = re.fullmatch(r"(.*?)(\d+)", stem)
    if not match or not match.group(1):
        return None, None
    return match.group(1), int(match.group(2))


def _lowest_free(taken: set[int]) -> int:
    n = 1
    while n in taken:
        n += 1
    return n


def _counted_path(directory: str | None, name: str) -> str:
    path = (directory or "").strip()
    return os.path.join(path, name) if path else name


def _series_base(directory: str | None, stem: str, ext: str) -> str:
    """Peel a trailing counter from *stem* to get the series prefix.

    The trailing run is matched as a full integer (``19``, not ``9``).
    A short sequence suffix (fewer than four digits: ``panorama1``,
    ``panorama2``, ``panorama19``) is always stripped so the stem is
    ``panorama`` and the next name is the lowest unused N — never
    ``panorama110`` or ``panorama21``. A 4+ digit literal (``img2024``)
    is left intact unless existing files matching
    ``^prefix(\\d+)<ext>$`` already look like a counter series
    (``prefix1.ext`` is present, or two or more consecutive counters
    exist even if file 1 is missing).
    """
    prefix, trailing = _split_trailing_counter(stem)
    if prefix is None or trailing is None:
        return stem
    if _is_sequence_suffix(trailing):
        return prefix
    taken = _taken_counters(directory, prefix, ext)
    if _is_counter_series(taken):
        return prefix
    return stem


def _is_sequence_suffix(value: int) -> bool:
    """True for a short counter (1–999), not a 4+ digit literal such as 2024."""
    return 1 <= value < 1000


def _is_counter_series(taken: set[int]) -> bool:
    """True when *taken* is an in-use counter series for a peeled prefix."""
    if 1 in taken:
        return True
    return any((n + 1) in taken for n in taken)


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
