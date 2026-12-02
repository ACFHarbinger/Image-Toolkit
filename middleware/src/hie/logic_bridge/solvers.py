"""Thin adapter over ``base.hie`` (the pybind11 binding for ``logic/src/{exact_solvers,
metaheuristics}.cpp``, wired into Image-Toolkit's central `base` extension —
see ``base/src/bindings.cpp``'s ``register_hie_*`` calls).

``HAVE_NATIVE_HIE`` is False whenever `base` can't be imported (e.g. running
middleware tests without the compiled extension, or on a platform where it
hasn't been built) — callers should fall back to the pure-Python reference
implementations in ``jobs/exact_dp.py`` / ``jobs/metaheuristics.py`` in that
case, which is exactly what those modules do.

`solve_color_harmonization`'s `clamp_beta` sequencing bug (stale `hi` read
before the low-bound correction) is FIXED as of 2026-08-12 — see
`.agent/cache/claude/hie_exact_solver_clamp_bug_20260812.md` for the
original repro and `logic/test/test_solvers.cpp`'s
`test_color_harmonization_clamp_beta_sequencing` for the regression test.
The remaining semantic question — the native path clamps `beta` into the
valid Lab range (a non-clipping guarantee), the naive unclamped transfer
reproduces the target's mean/std moments exactly, and for `alpha` far
enough from 1 the two are mathematically incompatible (clamp is
unsatisfiable on both bounds at once — see the code comment on
`clamp_beta` in `exact_solvers.cpp`) — was resolved as a product decision
(2026-08-12): **both are available, opt-in, defaulting to exact moments**.
`jobs/exact_dp.py`'s `_solve_color_harmonization` takes an
`enforce_bounds` flag; when `True` it either delegates to
`native_solve_color_harmonization` below (if `base.hie` is available) or
replicates the same fixed `clamp_beta` logic in pure Python (so the
behavior is identical whether or not the native extension is present).
Default (`enforce_bounds=False`) preserves the pre-existing exact-moment
contract `middleware/test/test_jobs.py::test_exact_solver_color_harmonization_matches_target_moments`
already asserted.

`solve_seam` has no such mismatch (masked-cell DP is identical on both
sides) and IS bridged below as `native_solve_seam` — available to callers
that want it, but not wired into `jobs/exact_dp.py`'s default dispatch:
`call_hie_exact_solver("seam", ...)`'s tests depend on the pure-Python
reference's per-row `report(JobProgress(...))` calls, which a single
blocking native call can't provide. (Native PSO/DE take an `on_iteration`
hook for progress and cancellation; `pipeline.OptimizationPipeline` wires it.)
Color harmonization has no such progress-reporting concern (it was never
incremental — a single closed-form computation), which is why it CAN be
wired into the default dispatch path when `enforce_bounds=True`, unlike
seam.

`native_solve_seam_np` (2026-08-12, Gemini's Phase 2 task 3/3) is a second
entry point for `solve_seam`, taking NumPy arrays directly instead of a
Python list of `SeamPixel`-like objects. `native_solve_seam`'s list
conversion goes through pybind11/stl.h's `std::vector<SeamPixel>` caster,
which constructs/destroys one Python `SeamPixel` object per grid cell —
measured ~9x slower than `native_solve_seam_np` for a 1080p grid (0.54s
vs 0.06s for the binding call alone, excluding building the Python list
in the first place, which the NumPy path skips entirely). Reads NumPy's
buffer directly via pybind11's buffer protocol (`array_t.request()`), no
per-element Python object round-trip — see `logic/src/exact_solvers_bindings.cpp`'s
`solve_seam_np` binding for the C++ side.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    import numpy as np

try:
    import backend

    HAVE_NATIVE_HIE = hasattr(backend, "hie")
except ImportError:
    backend = None  # type: ignore[assignment]
    HAVE_NATIVE_HIE = False

# Extensions built before PSO/DE took a seed and an iteration hook lack these
# config fields; seeded or cancellable native runs then need a rebuild.
HAVE_NATIVE_SOLVER_CONTROLS = HAVE_NATIVE_HIE and all(
    hasattr(cls, attr) for cls in (backend.hie.PSOConfig, backend.hie.DEConfig) for attr in ("seed", "on_iteration")
)

Bounds = Sequence[tuple[float, float]]
ObjectiveFn = Callable[[list[float]], float]
# (iterations completed, best fitness, best params) -> True to stop early.
IterationFn = Callable[[int, float, list[float]], bool]


class SeamPixelLike(Protocol):
    energy: float
    masked: bool


def native_solve_seam(energy_grid: Sequence[Sequence[SeamPixelLike]]):
    """Call `base.hie.solve_seam`. Raises if `HAVE_NATIVE_HIE` is False — check first.

    `energy_grid` is row-major (`energy_grid[row][col]`), matching
    `jobs/exact_dp.py`'s `SeamPixel`/`_solve_seam` convention — flattened
    here since the native signature takes a flat vector plus explicit
    `rows`/`cols`. Returns the native `base.hie.SeamResult` directly (same
    field names — `seam_x`, `total_energy`, `success`, `error` — as the
    Python reference's `SeamResult` dataclass, so callers can use either
    interchangeably without an adapter).
    """
    if not HAVE_NATIVE_HIE:
        raise RuntimeError("native HIE bindings are not available (base.hie not found)")
    rows = len(energy_grid)
    cols = len(energy_grid[0]) if rows else 0
    flat = [backend.hie.SeamPixel(px.energy, px.masked) for row in energy_grid for px in row]
    return backend.hie.solve_seam(flat, rows, cols)


def native_solve_seam_np(energy: "np.ndarray", mask: "np.ndarray | None" = None):
    """Call `base.hie.solve_seam_np` — NumPy-buffer entry point for `solve_seam`.

    `energy` is a 2D float array `(rows, cols)`; `mask` is an optional 2D
    array of the same shape (nonzero/truthy = masked/protected). Meaningfully
    faster than `native_solve_seam` for large grids since it reads NumPy's
    buffer directly instead of converting a Python list of `SeamPixel`
    objects element-by-element — see the module docstring for measured
    numbers. `numpy` is only imported here, not at module scope: it's an
    optional dependency of this package (the `restoration-opencv` extra),
    not a core one.

    Raises `RuntimeError` if `HAVE_NATIVE_HIE` is False — check first.
    """
    if not HAVE_NATIVE_HIE:
        raise RuntimeError("native HIE bindings are not available (base.hie not found)")
    import numpy as np

    energy_arr = np.asarray(energy, dtype=np.float32)
    if energy_arr.ndim != 2:
        raise ValueError(f"energy must be a 2D array, got shape {energy_arr.shape}")
    if mask is None:
        return backend.hie.solve_seam_np(energy_arr)
    mask_arr = np.asarray(mask, dtype=np.uint8)
    if mask_arr.shape != energy_arr.shape:
        raise ValueError(f"mask shape {mask_arr.shape} must match energy shape {energy_arr.shape}")
    return backend.hie.solve_seam_np(energy_arr, mask_arr)


class LayerColorStatsLike(Protocol):
    mean_l: float
    mean_a: float
    mean_b: float
    std_l: float
    std_a: float
    std_b: float


def native_solve_color_harmonization(source: LayerColorStatsLike, target: LayerColorStatsLike):
    """Call `base.hie.solve_color_harmonization` (clamps `beta` into the valid
    Lab range — a non-clipping guarantee). Raises if `HAVE_NATIVE_HIE` is
    False. See the module docstring for how this relates to
    `jobs/exact_dp.py`'s `enforce_bounds` flag. Returns the native
    `base.hie.ColorHarmonizationResult` directly (same field names —
    `alpha_l`/`beta_l`/.../`success`/`error` — as the Python reference's
    `ColorHarmonizationResult` dataclass).
    """
    if not HAVE_NATIVE_HIE:
        raise RuntimeError("native HIE bindings are not available (base.hie not found)")
    native_source = backend.hie.LayerColorStats(
        source.mean_l, source.mean_a, source.mean_b, source.std_l, source.std_a, source.std_b
    )
    native_target = backend.hie.LayerColorStats(
        target.mean_l, target.mean_a, target.mean_b, target.std_l, target.std_a, target.std_b
    )
    return backend.hie.solve_color_harmonization(native_source, native_target)


class CorrespondenceLike(Protocol):
    src_x: float
    src_y: float
    dst_x: float
    dst_y: float


def native_solve_alignment_gnc(
    correspondences: Sequence[CorrespondenceLike],
    gnc_iterations: int = 8,
    inlier_threshold: float = 3.0,
):
    """Call `base.hie.solve_alignment_gnc`. Raises if `HAVE_NATIVE_HIE` is False.

    Unlike `solve_seam`/PSO/DE, there is no pure-Python reference to fall
    back to — `jobs/exact_dp.py` deliberately never stubbed GNC-TLS
    alignment, since a meaningful implementation needs a real
    feature-correspondence pipeline, not something worth maintaining in
    parallel with the C++ version. This is the only way to run it.
    Returns the native `base.hie.AlignmentResult` directly (`model.tx/ty/scale`,
    `residual`, `inlier_count`, `success`, `error`).
    """
    if not HAVE_NATIVE_HIE:
        raise RuntimeError("native HIE bindings are not available (base.hie not found)")
    native_correspondences = [backend.hie.Correspondence(c.src_x, c.src_y, c.dst_x, c.dst_y) for c in correspondences]
    return backend.hie.solve_alignment_gnc(native_correspondences, gnc_iterations, inlier_threshold)


def validate_native_seed(seed: int | None) -> None:
    """Reject seeds the native solvers can't honour.

    Negative values mean "unseeded" in the C++ config, so passing one through
    would silently drop determinism.
    """
    if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2**63):
        raise ValueError(f"native solver seed must be an int in [0, 2**63), got {seed!r}")


def _native_config(name: str, seed: int | None, on_iteration: IterationFn | None):
    validate_native_seed(seed)
    if not HAVE_NATIVE_HIE:
        raise RuntimeError("native HIE bindings are not available (base.hie not found)")
    if (seed is not None or on_iteration is not None) and not HAVE_NATIVE_SOLVER_CONTROLS:
        raise RuntimeError(
            "the compiled backend.hie predates seeded/cancellable solvers; rebuild it with `just build::build-base`"
        )
    config = getattr(backend.hie, name)()
    if seed is not None:
        config.seed = seed
    if on_iteration is not None:
        config.on_iteration = on_iteration
    return config


def native_pso_solve(
    objective_fn: ObjectiveFn,
    bounds: Bounds,
    n_particles: int,
    max_iter: int,
    *,
    seed: int | None = None,
    on_iteration: IterationFn | None = None,
) -> list[float]:
    """Call `base.hie.pso_solve`. Raises if `HAVE_NATIVE_HIE` is False — check first.

    `seed=None` draws a fresh seed per call. `on_iteration` runs after every
    iteration; returning True stops the swarm and returns the best so far.
    """
    config = _native_config("PSOConfig", seed, on_iteration)
    config.n_particles = n_particles
    config.max_iter = max_iter
    native_bounds = [backend.hie.ParamBound(lo, hi) for lo, hi in bounds]
    result = backend.hie.pso_solve(objective_fn, native_bounds, config)
    return list(result.best_params)


def native_de_solve(
    objective_fn: ObjectiveFn,
    bounds: Bounds,
    population_size: int,
    max_iter: int,
    *,
    seed: int | None = None,
    on_iteration: IterationFn | None = None,
) -> list[float]:
    """Call `base.hie.de_solve`. Raises if `HAVE_NATIVE_HIE` is False — check first.

    `seed` and `on_iteration` behave as in `native_pso_solve`.
    """
    config = _native_config("DEConfig", seed, on_iteration)
    config.popsize = population_size
    config.max_iter = max_iter
    native_bounds = [backend.hie.ParamBound(lo, hi) for lo, hi in bounds]
    result = backend.hie.de_solve(objective_fn, native_bounds, config)
    return list(result.best_params)
