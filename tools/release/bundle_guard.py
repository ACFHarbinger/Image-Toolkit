#!/usr/bin/env python3
"""Refuse to package a PyInstaller bundle that carries secret material (#493).

The 1.0.0 AppImage and .deb shipped assets/secrets and assets/api because the
spec bundled all of assets/. The spec is fixed; this scan catches the next
regression from any source (spec, hooks, the wholesale submodules/ copy).

Usage: python tools/release/bundle_guard.py <dir> [<dir> ...]
"""

from __future__ import annotations

import fnmatch
import os
import sys
from pathlib import Path

SECRET_NAME_PATTERNS = (
    "*.p12",
    "*.pfx",
    "*.vault",
    "*.enc",
    "pepper*.txt",
    "token.json",
    "client_secret*",
    "*.env",
    ".env.*",
)
SECRET_DIRS = (("assets", "secrets"), ("assets", "api"))
# Placeholder dotenv files hold no values; the wholesale submodules/ copy may carry them.
ENV_TEMPLATES = (".env.example", ".env.sample", ".env.template")


class SecretMaterialError(RuntimeError):
    pass


def _is_tcl_encoding(parts: tuple[str, ...]) -> bool:
    # Tcl ships its codepage tables as tcl*/encoding/*.enc (PyInstaller:
    # _tcl_data/encoding/). Not secrets; flagging them would block a release.
    return len(parts) >= 2 and parts[-2] == "encoding" and any(p.lstrip("_").startswith("tcl") for p in parts[:-2])


def is_secret_path(rel_parts: tuple[str, ...]) -> bool:
    """Match a path relative to the bundle root, case-insensitively."""
    parts = tuple(p.lower() for p in rel_parts)
    if any(pair in SECRET_DIRS for pair in zip(parts, parts[1:], strict=False)):
        return True
    name = parts[-1]
    if name in ENV_TEMPLATES or not any(fnmatch.fnmatchcase(name, pat) for pat in SECRET_NAME_PATTERNS):
        return False
    return not (name.endswith(".enc") and _is_tcl_encoding(parts))


def find_secret_paths(root: Path) -> list[Path]:
    """Return every file under root that looks like secret material, sorted."""
    root = Path(root)
    if not root.is_dir():
        # A guard that walks nothing would pass silently.
        raise FileNotFoundError(f"bundle directory not found: {root}")
    hits = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            path = Path(dirpath) / name
            if is_secret_path(path.relative_to(root).parts):
                hits.append(path)
    return sorted(hits)


def assert_bundle_clean(root: Path, limit: int = 50) -> None:
    root = Path(root)
    hits = find_secret_paths(root)
    if not hits:
        return
    listing = "\n".join(f"  {p.relative_to(root)}" for p in hits[:limit])
    if len(hits) > limit:
        listing += f"\n  ... and {len(hits) - limit} more"
    raise SecretMaterialError(
        f"{len(hits)} secret-looking file(s) in {root}; refusing to package. "
        f"Fix the PyInstaller spec datas so they are not bundled:\n{listing}"
    )


def main(argv: list[str] | None = None) -> int:
    roots = sys.argv[1:] if argv is None else argv
    if not roots:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    status = 0
    for root in roots:
        try:
            assert_bundle_clean(Path(root))
        except (SecretMaterialError, FileNotFoundError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
