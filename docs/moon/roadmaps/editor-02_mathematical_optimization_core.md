# Roadmap 02: Mathematical Optimization Core

> **Status:** Complete. Solvers are in `backend/src/hie/`; jobs are in `middleware/src/hie/jobs/`. Baselines are in [editor-benchmarks.md](../../guides/editor-benchmarks.md). Tracking: Image-Toolkit #1050.

## Executive Summary

Exact solvers cover seam routing, layer alignment, and color harmonization. Particle swarm optimization (PSO) and differential evolution (DE) cover non-convex filter and layout search. Both families are selectable through one cancellable job contract, with a pure-Python reference where one exists and a `backend.hie` binding for the C++ implementations.

## Technical Specifications

### 1. Exact solvers (`backend/src/hie/src/exact_solvers.cpp`)

- **Seam routing:** Energy-minimizing boundary paths. Masked cells are barriers. An opt-in AVX2/NEON row fill (`HIE_ENABLE_SIMD_SEAM`, default off) matches the scalar path bit for bit. `solve_seam_np` reads NumPy buffers instead of a Python list of pixels.
- **GNC-TLS alignment:** 2D translation and scale with Cauchy outlier rejection. Native only; there is no Python reference.
- **Color harmonization:** Per-channel affine Lab transfer. `enforce_bounds=False` (the default) keeps exact moment matching. `enforce_bounds=True` clamps `beta` into range, via native when `backend.hie` is present and via the Python `_clamp_beta` mirror otherwise.

### 2. Metaheuristics (`backend/src/hie/src/metaheuristics.cpp`, `middleware/src/hie/jobs/metaheuristics.py`)

- **PSO** autotunes non-convex filter stacks.
- **DE** searches non-convex placement and packing.
- Each native solve owns its own `std::mt19937`. A `seed >= 0` is applied through `seed_seq` over both 32-bit halves; `-1` means `random_device`. Python `seed` must be in `[0, 2**63)`.
- `on_iteration(iteration, best_fitness, best_params) -> bool` reports progress. Returning true stops the run and marks it cancelled.

## Delivery

| Phase | Milestone | Status | Where |
|---|---|:---:|---|
| **2.1** | Exact DP and GNC solvers | Done | `backend/src/hie/src/exact_solvers.cpp`, bindings in `exact_solvers_bindings.cpp` |
| **2.2** | PSO | Done | `pso_solve` in `backend/src/hie/src/metaheuristics.cpp` |
| **2.3** | Differential evolution | Done | `de_solve` in the same file |
| **2.4** | Middleware jobs | Done | `middleware/src/hie/jobs/` (`base.py`, `exact_dp.py`, `metaheuristics.py`) and `middleware/src/hie/logic_bridge/solvers.py` |

`call_hie_exact_solver` covers seam and color harmonization. `call_hie_alignment_gnc`, `call_hie_pso`, and `call_hie_de` cover the other three. Seam, PSO, and DE keep the Python reference as the default job body so progress stays incremental; `OptimizationPipeline` selects the native backend explicitly. GNC-TLS raises `RuntimeError` when `backend.hie` is missing.

## Acceptance

- One job contract selects exact and heuristic solvers. `JobResult.metadata` is `{solver, config_version, backend, seed, params}` from `SOLVER_CONFIG_VERSION` / `solver_metadata()` in `middleware/src/hie/jobs/base.py`, including on failure and cancel.
- Progress and cancellation are cooperative (`CancelToken` between iterations; native `on_iteration`). `JobHandle` runs off the UI thread.
- The same seed replays a native run only on the same standard library. Tests: `middleware/test/hie/test_jobs.py`, `test_pipeline_optimization.py`, `test_reproducibility.py`, and `backend/src/hie/test/test_solvers.cpp`.
- Timing baselines: `backend/src/hie/benchmark/solvers_benchmark.cpp` and `middleware/scripts/hie_benchmark_jobs.py`, recorded in [editor-benchmarks.md](../../guides/editor-benchmarks.md).
