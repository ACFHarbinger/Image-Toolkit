"""Reproducibility guarantees for the seeded metaheuristic jobs.

Called out as remaining Track 02 work in AGENT_BUS.md / the tracking issues
alongside benchmarks. Distinct from test_jobs.py's convergence-quality
checks ("does it find something close to the known optimum"): these verify
the stronger, narrower property that a given seed always produces the exact
same trajectory — required for reproducible cache keys / undo-redo replay
per the document model's determinism goals (see
hie_phase1_implementation_20260812.md's "reproducible cache keys").
"""

import pytest
from middleware.src.hie.jobs import call_hie_de, call_hie_pso
from middleware.src.hie.logic_bridge.solvers import HAVE_NATIVE_SOLVER_CONTROLS, native_de_solve, native_pso_solve
from middleware.src.hie.pipeline import OptimizationPipeline

requires_native_controls = pytest.mark.skipif(
    not HAVE_NATIVE_SOLVER_CONTROLS, reason="compiled backend.hie missing or built without native seeding"
)


def _quadratic(p: list[float]) -> float:
    x, y = p
    return (x - 3.0) ** 2 + (y + 2.0) ** 2


def test_pso_same_seed_is_bit_identical_across_runs():
    bounds = [(-10.0, 10.0), (-10.0, 10.0)]
    results = [
        call_hie_pso({}, _quadratic, bounds, n_particles=12, max_iter=15, seed=42).result(timeout=5) for _ in range(3)
    ]
    assert all(r.ok for r in results)
    first = results[0].value
    for other in results[1:]:
        assert other.value == first  # exact equality, not approx — same seed must replay identically


def test_pso_different_seeds_are_free_to_diverge():
    bounds = [(-10.0, 10.0), (-10.0, 10.0)]
    a = call_hie_pso({}, _quadratic, bounds, n_particles=12, max_iter=15, seed=1).result(timeout=5).value
    b = call_hie_pso({}, _quadratic, bounds, n_particles=12, max_iter=15, seed=2).result(timeout=5).value
    # Not a strict requirement that they differ (a coincidence is possible for
    # a trivial objective), but for this bounded random walk it's true in
    # practice and catches a seed parameter being silently ignored.
    assert a != b


def test_de_same_seed_is_bit_identical_across_runs():
    bounds = [(-10.0, 10.0), (-10.0, 10.0)]
    results = [
        call_hie_de({}, _quadratic, bounds, population_size=12, max_iter=15, seed=7).result(timeout=5) for _ in range(3)
    ]
    assert all(r.ok for r in results)
    first = results[0].value
    for other in results[1:]:
        assert other.value == first


def test_de_different_seeds_are_free_to_diverge():
    bounds = [(-10.0, 10.0), (-10.0, 10.0)]
    a = call_hie_de({}, _quadratic, bounds, population_size=12, max_iter=15, seed=1).result(timeout=5).value
    b = call_hie_de({}, _quadratic, bounds, population_size=12, max_iter=15, seed=2).result(timeout=5).value
    assert a != b


@requires_native_controls
@pytest.mark.parametrize(
    ("solve", "size_kwarg"), [(native_pso_solve, "n_particles"), (native_de_solve, "population_size")]
)
def test_native_same_seed_is_bit_identical_across_runs(solve, size_kwarg):
    bounds = [(-10.0, 10.0), (-10.0, 10.0)]

    def run(seed):
        return solve(_quadratic, bounds, max_iter=15, seed=seed, **{size_kwarg: 6})

    first = run(42)
    run(None)  # an unseeded call in between must not shift the seeded stream
    assert run(42) == first
    assert run(43) != first


@requires_native_controls
@pytest.mark.parametrize("method", ["pso", "differential_evolution"])
def test_pipeline_native_backend_honours_seed(method):
    bounds = [(-10.0, 10.0), (-10.0, 10.0)]
    run = getattr(OptimizationPipeline(), method)
    a, b, other = (
        run(_quadratic, bounds, backend="native", max_iter=15, seed=seed).result(timeout=10) for seed in (11, 11, 12)
    )
    assert a.ok and b.ok and other.ok
    assert a.value == b.value
    assert other.value != a.value
    assert a.metadata["seed"] == 11
