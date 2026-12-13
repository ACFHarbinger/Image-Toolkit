"""Tests for `logic_bridge.solvers` — the thin `base.hie` adapter.

Previously untested: `HAVE_NATIVE_HIE`'s fallback-unavailable error path is
exercised unconditionally; the native-path assertions run only when the
compiled `base` extension is importable (`HAVE_NATIVE_HIE`), since this
suite must also pass in a middleware-only install with no C++ extension.
"""

import importlib.util

import pytest
from middleware.src.hie.jobs.exact_dp import Correspondence, SeamPixel
from middleware.src.hie.logic_bridge.solvers import (
    HAVE_NATIVE_HIE,
    HAVE_NATIVE_SOLVER_CONTROLS,
    native_de_solve,
    native_pso_solve,
    native_solve_alignment_gnc,
    native_solve_seam,
    native_solve_seam_np,
    validate_native_seed,
)

requires_native = pytest.mark.skipif(not HAVE_NATIVE_HIE, reason="compiled base.hie extension not available")
requires_native_controls = pytest.mark.skipif(
    not HAVE_NATIVE_SOLVER_CONTROLS, reason="compiled backend.hie missing or built without seeded/cancellable solvers"
)
HAVE_NUMPY = importlib.util.find_spec("numpy") is not None
requires_native_and_numpy = pytest.mark.skipif(
    not (HAVE_NATIVE_HIE and HAVE_NUMPY), reason="requires both compiled base.hie and numpy"
)


def _sphere(p: list[float]) -> float:
    return sum(x * x for x in p)


@requires_native
def test_native_pso_solve_minimizes_sphere():
    best = native_pso_solve(_sphere, [(-10.0, 10.0), (-10.0, 10.0)], n_particles=20, max_iter=100)
    assert _sphere(best) < 0.1


@requires_native
def test_native_de_solve_minimizes_sphere():
    best = native_de_solve(_sphere, [(-10.0, 10.0), (-10.0, 10.0)], population_size=20, max_iter=100)
    assert _sphere(best) < 0.1


@requires_native
def test_native_solve_seam_avoids_masked_barrier():
    # Column 1 is a full-height masked barrier; the seam must route around it.
    grid = [
        [SeamPixel(1.0), SeamPixel(0.0, masked=True), SeamPixel(1.0)],
        [SeamPixel(1.0), SeamPixel(0.0, masked=True), SeamPixel(1.0)],
        [SeamPixel(1.0), SeamPixel(0.0, masked=True), SeamPixel(1.0)],
    ]
    result = native_solve_seam(grid)
    assert result.success
    assert all(x != 1 for x in result.seam_x)


@requires_native
def test_native_solve_seam_prefers_zero_energy_column():
    grid = [
        [SeamPixel(1.0), SeamPixel(0.0), SeamPixel(1.0)],
        [SeamPixel(1.0), SeamPixel(0.0), SeamPixel(1.0)],
        [SeamPixel(1.0), SeamPixel(0.0), SeamPixel(1.0)],
    ]
    result = native_solve_seam(grid)
    assert result.success
    assert all(x == 1 for x in result.seam_x)


@requires_native_and_numpy
def test_native_solve_seam_np_matches_list_based_native_solve_seam():
    import numpy as np

    energy = np.array([[1, 0, 1], [1, 0, 1], [1, 0, 1]], dtype=np.float32)
    mask = np.zeros((3, 3), dtype=np.uint8)
    mask[:, 1] = 1  # mask column 1 -- seam must route around it

    np_result = native_solve_seam_np(energy, mask)
    grid = [
        [SeamPixel(1.0), SeamPixel(0.0, masked=True), SeamPixel(1.0)],
        [SeamPixel(1.0), SeamPixel(0.0, masked=True), SeamPixel(1.0)],
        [SeamPixel(1.0), SeamPixel(0.0, masked=True), SeamPixel(1.0)],
    ]
    list_result = native_solve_seam(grid)

    assert np_result.success and list_result.success
    assert list(np_result.seam_x) == list(list_result.seam_x)
    assert np_result.total_energy == pytest.approx(list_result.total_energy)


@requires_native_and_numpy
def test_native_solve_seam_np_without_mask():
    import numpy as np

    energy = np.array([[1, 0, 1], [1, 0, 1], [1, 0, 1]], dtype=np.float32)
    result = native_solve_seam_np(energy)
    assert result.success
    assert all(x == 1 for x in result.seam_x)


@requires_native_and_numpy
def test_native_solve_seam_np_rejects_mismatched_mask_shape():
    import numpy as np

    energy = np.zeros((3, 3), dtype=np.float32)
    with pytest.raises(ValueError, match="shape"):
        native_solve_seam_np(energy, np.zeros((2, 2), dtype=np.uint8))


@requires_native
def test_native_solve_alignment_gnc_recovers_pure_translation():
    # dst = src + (10, -5), no scale or outliers — GNC should recover this exactly.
    correspondences = [
        Correspondence(src_x=float(i), src_y=float(i * 2), dst_x=float(i) + 10.0, dst_y=float(i * 2) - 5.0)
        for i in range(20)
    ]
    result = native_solve_alignment_gnc(correspondences)
    assert result.success
    assert result.model.tx == pytest.approx(10.0, abs=1e-2)
    assert result.model.ty == pytest.approx(-5.0, abs=1e-2)
    assert result.model.scale == pytest.approx(1.0, abs=1e-2)
    assert result.inlier_count == 20


def test_native_functions_raise_when_unavailable(monkeypatch):
    monkeypatch.setattr("middleware.src.hie.logic_bridge.solvers.HAVE_NATIVE_HIE", False)
    with pytest.raises(RuntimeError):
        native_pso_solve(_sphere, [(-1.0, 1.0)], n_particles=4, max_iter=1)
    with pytest.raises(RuntimeError):
        native_de_solve(_sphere, [(-1.0, 1.0)], population_size=4, max_iter=1)
    with pytest.raises(RuntimeError):
        native_solve_seam([[SeamPixel(0.0)]])
    with pytest.raises(RuntimeError):
        native_solve_alignment_gnc([Correspondence(0.0, 0.0, 1.0, 1.0)])
    with pytest.raises(RuntimeError):
        native_solve_seam_np([[0.0]])


@pytest.mark.parametrize("seed", [-1, True, 2**63, 1.5])
def test_validate_native_seed_rejects_values_the_native_config_cannot_hold(seed):
    with pytest.raises(ValueError, match="seed"):
        validate_native_seed(seed)


def test_validate_native_seed_accepts_none_and_the_int64_range():
    for seed in (None, 0, 2**63 - 1):
        validate_native_seed(seed)


def test_native_controls_ask_for_a_rebuild_on_a_stale_extension(monkeypatch):
    monkeypatch.setattr("middleware.src.hie.logic_bridge.solvers.HAVE_NATIVE_HIE", True)
    monkeypatch.setattr("middleware.src.hie.logic_bridge.solvers.HAVE_NATIVE_SOLVER_CONTROLS", False)
    with pytest.raises(RuntimeError, match="rebuild"):
        native_pso_solve(_sphere, [(-1.0, 1.0)], n_particles=4, max_iter=1, seed=1)
    with pytest.raises(RuntimeError, match="rebuild"):
        native_de_solve(_sphere, [(-1.0, 1.0)], population_size=4, max_iter=1, on_iteration=lambda *_: False)


@requires_native_controls
@pytest.mark.parametrize(
    ("solve", "size_kwarg"), [(native_pso_solve, "n_particles"), (native_de_solve, "population_size")]
)
def test_native_on_iteration_reports_progress_and_can_stop_early(solve, size_kwarg):
    seen = []

    def on_iteration(iteration, best, params):
        seen.append((iteration, best, list(params)))
        return iteration == 2

    best = solve(
        _sphere, [(-10.0, 10.0), (-10.0, 10.0)], max_iter=100, seed=0, on_iteration=on_iteration, **{size_kwarg: 6}
    )
    assert [iteration for iteration, _, _ in seen] == [1, 2]
    assert seen[0][1] >= seen[1][1]
    assert seen[-1][2] == best
