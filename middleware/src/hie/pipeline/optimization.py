"""Explicit native/reference optimization selection for the HIE pipeline."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from middleware.src.hie.jobs import JobHandle, JobProgress, call_hie_de, call_hie_pso, solver_metadata, submit_job
from middleware.src.hie.logic_bridge.solvers import (
    HAVE_NATIVE_HIE,
    HAVE_NATIVE_SOLVER_CONTROLS,
    native_de_solve,
    native_pso_solve,
    validate_native_seed,
)

Bounds = Sequence[tuple[float, float]]
ObjectiveFn = Callable[[list[float]], float]


class OptimizationUnavailable(RuntimeError):
    """Raised when an explicitly requested optimization backend is unavailable."""


class OptimizationPipeline:
    """Dispatch PSO/DE while preserving the shared cancellable job contract.

    The reference backend is the default because it remains available in
    middleware-only installations. Native execution is explicit; it honours
    `seed`, reports per-iteration progress and polls the job's cancel token
    after every iteration, like the reference backend.
    """

    @staticmethod
    def capabilities() -> dict[str, bool]:
        return {"reference": True, "native": HAVE_NATIVE_SOLVER_CONTROLS}

    def pso(
        self,
        objective_fn: ObjectiveFn,
        bounds: Bounds,
        *,
        backend: str = "reference",
        params: dict[str, float] | None = None,
        n_particles: int = 24,
        max_iter: int = 40,
        seed: int | None = None,
    ) -> JobHandle[list[float]]:
        if backend == "reference":
            return call_hie_pso(params or {}, objective_fn, bounds, n_particles, max_iter, seed=seed)
        if backend == "native":
            self._require_native()
            validate_native_seed(seed)
            return submit_job(
                lambda token, report: self._native_body(
                    native_pso_solve, objective_fn, bounds, n_particles, max_iter, seed, token, report
                ),
                metadata=solver_metadata("pso", "native", seed=seed, n_particles=n_particles, max_iter=max_iter),
            )
        raise ValueError(f"unknown optimization backend: {backend!r}")

    def differential_evolution(
        self,
        objective_fn: ObjectiveFn,
        bounds: Bounds,
        *,
        backend: str = "reference",
        params: dict[str, float] | None = None,
        population_size: int = 24,
        max_iter: int = 60,
        seed: int | None = None,
    ) -> JobHandle[list[float]]:
        if backend == "reference":
            return call_hie_de(params or {}, objective_fn, bounds, population_size, max_iter, seed=seed)
        if backend == "native":
            self._require_native()
            validate_native_seed(seed)
            return submit_job(
                lambda token, report: self._native_body(
                    native_de_solve, objective_fn, bounds, population_size, max_iter, seed, token, report
                ),
                metadata=solver_metadata("de", "native", seed=seed, population_size=population_size, max_iter=max_iter),
            )
        raise ValueError(f"unknown optimization backend: {backend!r}")

    @staticmethod
    def _native_body(solver, objective_fn, bounds, population_size, max_iter, seed, token, report):
        def on_iteration(iteration: int, best_score: float, best_params: list[float]) -> bool:
            report(
                JobProgress(
                    fraction=iteration / max_iter,
                    message=f"iteration {iteration}/{max_iter}",
                    payload={"best_score": best_score, "best_params": list(best_params)},
                )
            )
            return token.cancelled

        result = solver(objective_fn, bounds, population_size, max_iter, seed=seed, on_iteration=on_iteration)
        token.raise_if_cancelled()
        report(JobProgress(1.0, "native optimization complete"))
        return result

    @staticmethod
    def _require_native() -> None:
        if not HAVE_NATIVE_HIE:
            raise OptimizationUnavailable("native optimization requires Image-Toolkit's compiled base.hie extension")
        if not HAVE_NATIVE_SOLVER_CONTROLS:
            raise OptimizationUnavailable(
                "native optimization needs a base.hie extension with seeded, cancellable solvers; "
                "rebuild it with `just build::build-base`"
            )
