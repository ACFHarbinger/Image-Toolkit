"""Shared pytest fixtures for the absorbed ASP stitching tests.

Stitching code, benchmarks and tests still import the pre-absorption names
``asp_backend``, ``asp_backend_benchmark``, ``asp_backend_evaluation``,
``middleware.src.stitching_{benchmark,evaluation}`` and ``asp_gui``. They are
served here as aliases of the real packages, so both spellings return the
same module objects.
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.abc
import importlib.util
import sys

import numpy as np
import pytest

_ALIASES = {
    "asp_backend": "middleware.src.stitching",
    "asp_backend_benchmark": "middleware.benchmark.asp",
    "asp_backend_evaluation": "middleware.benchmark.asp.evaluation",
    "middleware.src.stitching_benchmark": "middleware.benchmark.asp",
    "middleware.src.stitching_evaluation": "middleware.benchmark.asp.evaluation",
    "asp_gui": "gui.src.legacy.asp_gui",
}


class _AliasLoader(importlib.abc.Loader):
    def __init__(self, target: str) -> None:
        self._target = target
        self._target_spec = None

    def create_module(self, spec):
        module = importlib.import_module(self._target)
        self._target_spec = module.__spec__
        return module

    def exec_module(self, module) -> None:
        # The import system stamps the alias spec onto the module it got from
        # create_module; restore the real one so importlib.reload() still
        # re-executes the module instead of resolving the alias again.
        module.__spec__ = self._target_spec


class _AliasFinder(importlib.abc.MetaPathFinder):
    """Resolve ``<alias>.x`` to the already-imported ``<target>.x``.

    Loading a package a second time under an alias (what this conftest used
    to do) gave every module two copies, so a monkeypatch or singleton reset
    applied to one spelling missed code that imported the other.
    """

    def find_spec(self, fullname, path=None, target=None):
        for alias, real in _ALIASES.items():
            if fullname != alias and not fullname.startswith(alias + "."):
                continue
            real_name = real + fullname[len(alias) :]
            try:
                real_spec = importlib.util.find_spec(real_name)
            except ImportError:
                return None
            if real_spec is None:
                return None
            return importlib.util.spec_from_loader(
                fullname,
                _AliasLoader(real_name),
                is_package=real_spec.submodule_search_locations is not None,
            )
        return None


if not any(isinstance(f, _AliasFinder) for f in sys.meta_path):
    sys.meta_path.insert(0, _AliasFinder())
for _alias in _ALIASES:
    if _alias != "asp_gui":  # Qt; imported only by the tests that need it
        importlib.import_module(_alias)


# ----------------------------------------------------------------------
# gc_heavy marker — used by memory-heavy rendering/alignment tests
# (test_compositing.py, test_filter_edges.py, test_hitl_session.py). It was
# referenced with no registration and no effect; here it is both. Running a
# full collection + a glibc heap trim after each marked test keeps large
# NumPy/OpenCV buffers from accumulating across a long run on this repo's
# memory-tight host (see AGENTS.md RESOURCE RULE).
# ----------------------------------------------------------------------


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "gc_heavy: force a gc.collect() + malloc_trim after each test in this "
        "module (memory-heavy rendering/alignment cases)",
    )


def pytest_runtest_teardown(item: pytest.Item) -> None:
    if item.get_closest_marker("gc_heavy") is None:
        return
    import ctypes
    import ctypes.util
    import gc

    gc.collect()
    libc_name = ctypes.util.find_library("c")
    if libc_name:
        # non-glibc / no malloc_trim: the gc.collect() still ran
        with contextlib.suppress(OSError, AttributeError, ValueError):
            ctypes.CDLL(libc_name).malloc_trim(0)


# ----------------------------------------------------------------------
# Anime stitch pipeline helpers
# Shared builders for backend/test/ alignment, core, and rendering tests —
# pure NumPy/OpenCV so tests run without any GPU or model dependency.
# Recovered from Image-Toolkit's backend/test/conftest.py (this repo's
# tests were split out of that repo but the fixture helpers were dropped
# in the split / "S200 great trim").
# ----------------------------------------------------------------------


def make_frame(h: int = 480, w: int = 640, color=(128, 128, 128)) -> np.ndarray:
    """BGR uint8 frame filled with a solid colour."""
    return np.full((h, w, 3), color, dtype=np.uint8)


def make_gradient_frame(h: int = 480, w: int = 640, top=100, bottom=180) -> np.ndarray:
    """BGR frame with a vertical brightness gradient (mimics scene lighting)."""
    grad = np.linspace(top, bottom, h, dtype=np.float32)
    frame = np.stack([grad] * w, axis=1)[:, :, np.newaxis]
    return np.repeat(frame, 3, axis=2).astype(np.uint8)


def make_translation_affine(tx: float = 0.0, ty: float = 0.0) -> np.ndarray:
    """Identity 2x3 affine with specified translation."""
    M = np.eye(2, 3, dtype=np.float32)
    M[0, 2] = tx
    M[1, 2] = ty
    return M


def make_rotation_affine(tx: float, ty: float, angle_deg: float = 5.0) -> np.ndarray:
    """2x3 affine with translation AND a small rotation (off-diagonal elements)."""
    theta = np.deg2rad(angle_deg)
    return np.array(
        [
            [np.cos(theta), -np.sin(theta), tx],
            [np.sin(theta), np.cos(theta), ty],
        ],
        dtype=np.float32,
    )


def make_edge(
    i: int,
    j: int,
    dx: float = 0.0,
    dy: float = 300.0,
    n_pts: int = 50,
    weight: float = 1.0,
) -> dict:
    """Synthetic edge dict matching the format produced by the matching stages."""
    M = np.array([[1.0, 0.0, dx], [0.0, 1.0, dy]], dtype=np.float32)
    rng = np.random.default_rng(i * 1000 + j)
    pts_i = rng.uniform(50, 400, (n_pts, 2)).astype(np.float32)
    pts_j = pts_i + np.array([dx, dy], dtype=np.float32)
    return {"i": i, "j": j, "M": M, "pts_i": pts_i, "pts_j": pts_j, "weight": weight}


def compute_ty_gaps(affines: list) -> np.ndarray:
    """Extract sorted ty values and return consecutive gaps."""
    tys = sorted(float(a[1, 2]) for a in affines)
    return np.diff(tys)


@pytest.fixture
def single_frame():
    return make_frame(h=200, w=300)


@pytest.fixture
def three_frames():
    return [make_frame(h=200, w=300, color=(c, c, c)) for c in (80, 128, 180)]


@pytest.fixture
def chain_edges_300():
    """Perfect sequential chain: 4 frames, each 300 px below the previous."""
    return [make_edge(i, i + 1, dx=0.0, dy=300.0) for i in range(3)]


@pytest.fixture
def chain_edges_5frames():
    """5-frame sequential chain with dy=250."""
    return [make_edge(i, i + 1, dx=0.0, dy=250.0) for i in range(4)]
