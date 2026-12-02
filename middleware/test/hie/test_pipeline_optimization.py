import itertools
import threading
import time

import pytest
from middleware.src.hie.jobs import SOLVER_CONFIG_VERSION, JobStatus
from middleware.src.hie.logic_bridge.solvers import HAVE_NATIVE_SOLVER_CONTROLS
from middleware.src.hie.pipeline import OptimizationPipeline, OptimizationUnavailable, optimization

requires_native_controls = pytest.mark.skipif(
    not HAVE_NATIVE_SOLVER_CONTROLS, reason="compiled backend.hie missing or built without seeded/cancellable solvers"
)

# (pipeline method, bridge function it dispatches to, population-size keyword)
NATIVE_METHODS = [
    ("pso", "native_pso_solve", "n_particles"),
    ("differential_evolution", "native_de_solve", "population_size"),
]


def _sphere(values):
    return sum(value * value for value in values)


def test_optimization_pipeline_defaults_to_cancellable_reference_jobs():
    pipeline = OptimizationPipeline()
    result = pipeline.pso(_sphere, [(-1, 1)], max_iter=3, seed=7).result(5)
    assert result.ok
    assert len(result.value) == 1
    assert pipeline.capabilities()["reference"] is True
    assert result.metadata["backend"] == "reference"
    assert result.metadata["seed"] == 7


def test_native_backend_is_explicit_and_reports_when_extension_is_unavailable():
    pipeline = OptimizationPipeline()
    if pipeline.capabilities()["native"]:
        pytest.skip("native base.hie extension is available in this environment")
    with pytest.raises(OptimizationUnavailable, match="base.hie"):
        pipeline.differential_evolution(_sphere, [(-1, 1)], backend="native")


def test_native_backend_asks_for_a_rebuild_when_extension_predates_solver_controls(monkeypatch):
    monkeypatch.setattr(optimization, "HAVE_NATIVE_HIE", True)
    monkeypatch.setattr(optimization, "HAVE_NATIVE_SOLVER_CONTROLS", False)
    with pytest.raises(OptimizationUnavailable, match="rebuild"):
        OptimizationPipeline().pso(_sphere, [(-1, 1)], backend="native", seed=1)


@pytest.fixture
def fake_native(monkeypatch):
    """Pretend the controls-capable extension is present; each test installs its own solver."""
    monkeypatch.setattr(optimization, "HAVE_NATIVE_HIE", True)
    monkeypatch.setattr(optimization, "HAVE_NATIVE_SOLVER_CONTROLS", True)

    def install(name, solver):
        monkeypatch.setattr(optimization, name, solver)

    return install


@pytest.mark.parametrize(("method", "solver_name", "size_kwarg"), NATIVE_METHODS)
def test_native_backend_forwards_seed_and_reports_each_iteration(fake_native, method, solver_name, size_kwarg):
    calls = []

    def solver(_objective_fn, bounds, size, max_iter, *, seed, on_iteration):
        calls.append((size, max_iter, seed))
        for iteration in range(1, max_iter + 1):
            assert on_iteration(iteration, 1.0 / iteration, [0.25] * len(bounds)) is False
        return [0.25] * len(bounds)

    fake_native(solver_name, solver)
    handle = getattr(OptimizationPipeline(), method)(
        _sphere, [(-1, 1), (-1, 1)], backend="native", max_iter=3, seed=5, **{size_kwarg: 6}
    )
    result = handle.result(timeout=5)

    assert result.ok and result.value == [0.25, 0.25]
    assert calls == [(6, 3, 5)]
    progress = handle.drain_progress()
    assert [round(p.fraction, 4) for p in progress] == [round(1 / 3, 4), round(2 / 3, 4), 1.0, 1.0]
    assert progress[1].payload == {"best_score": 0.5, "best_params": [0.25, 0.25]}
    assert result.metadata == {
        "solver": "pso" if method == "pso" else "de",
        "config_version": SOLVER_CONFIG_VERSION,
        "backend": "native",
        "seed": 5,
        "params": {size_kwarg: 6, "max_iter": 3},
    }


@pytest.mark.parametrize(("method", "solver_name", "size_kwarg"), NATIVE_METHODS)
def test_native_backend_stops_the_solver_when_cancelled(fake_native, method, solver_name, size_kwarg):
    first_iteration_done = threading.Event()
    cancel_sent = threading.Event()
    stopped_at = []

    def solver(_objective_fn, bounds, _size, max_iter, *, seed, on_iteration):
        for iteration in range(1, max_iter + 1):
            if on_iteration(iteration, 0.0, [0.0] * len(bounds)):
                stopped_at.append(iteration)
                break
            first_iteration_done.set()
            assert cancel_sent.wait(timeout=5)
        return [0.0] * len(bounds)

    fake_native(solver_name, solver)
    handle = getattr(OptimizationPipeline(), method)(_sphere, [(-1, 1)], backend="native", max_iter=100)
    assert first_iteration_done.wait(timeout=5)
    handle.cancel()
    cancel_sent.set()
    result = handle.result(timeout=5)

    assert result.status is JobStatus.CANCELLED
    assert stopped_at == [2]
    assert result.metadata["backend"] == "native"


def test_native_backend_rejects_a_seed_it_cannot_honour(fake_native):
    with pytest.raises(ValueError, match="seed"):
        OptimizationPipeline().pso(_sphere, [(-1, 1)], backend="native", seed=-1)


@requires_native_controls
@pytest.mark.parametrize(("method", "_solver_name", "size_kwarg"), NATIVE_METHODS)
def test_native_backend_cancels_a_long_native_run(method, _solver_name, size_kwarg):
    abort = threading.Event()
    counter = itertools.count()

    def objective(_values):
        if abort.is_set():  # unwinds the native loop if cancellation is broken
            raise RuntimeError("test teardown")
        return -float(next(counter))  # always improving, so the solver never stalls out

    handle = getattr(OptimizationPipeline(), method)(
        objective, [(-1.0, 1.0)], backend="native", max_iter=10_000_000, seed=3, **{size_kwarg: 4}
    )
    try:
        deadline = time.monotonic() + 5
        while handle.latest_progress() is None:
            assert time.monotonic() < deadline, "native run reported no progress"
            time.sleep(0.005)
        handle.cancel()
        result = handle.result(timeout=5)
    finally:
        abort.set()

    assert result.status is JobStatus.CANCELLED
    progress = handle.drain_progress()
    assert progress and all(p.fraction < 1.0 for p in progress)
    assert set(progress[-1].payload) == {"best_score", "best_params"}
    assert len(progress[-1].payload["best_params"]) == 1
