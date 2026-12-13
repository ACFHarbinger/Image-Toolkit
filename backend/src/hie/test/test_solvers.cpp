/// @file test_solvers.cpp
/// @brief Unit tests for exact_solvers and metaheuristics.

#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <limits>
#include <random>
#include <vector>

#include "exact_solvers.hpp"
#include "greet.hpp"
#include "metaheuristics.hpp"
#include "render_graph.hpp"

using namespace hybrid_image_editor;

static void test_greet_and_document() {
    assert(greet("Hybrid-Image-Editor") == "Hello, Hybrid-Image-Editor!");
    assert(greet("world") == "Hello, world!");

    Document document;
    document.document_id = "document-1";
    Frame frame;
    frame.index = 0;
    frame.asset_id = "source.png";
    frame.timestamp_ms = 0.0;
    document.frame_sequence.frames.push_back(frame);
    assert(kDocumentSchemaVersion >= 2U);
    assert(document.frame_sequence.frames.size() == 1U);
    assert(document.frame_sequence.frames[0].asset_id == "source.png");

    Layer layer;
    layer.id = "layer-0";
    layer.name = "Background";
    layer.opacity = 0.8;
    layer.blend_mode = "multiply";
    layer.visible = true;
    ModifierNode node;
    node.id = "node-0";
    node.type = "superres";
    node.enabled = true;
    layer.modifiers.push_back(node);
    assert(layer.modifiers.size() == 1U);
    assert(layer.blend_mode == "multiply");
    std::printf("[PASS] test_greet_and_document\n");
}

#if defined(HIE_ENABLE_SIMD_SEAM)
// Standalone reimplementation of solve_seam's pre-SIMD scalar algorithm,
// used only as a ground truth to verify the vectorized fast path in
// exact_solvers.cpp produces bit-for-bit identical output -- deliberately
// NOT sharing code with exact_solvers.cpp, so a bug in the SIMD path can't
// hide behind a shared bug in a shared helper.
static SeamResult solve_seam_reference_scalar(
        const std::vector<SeamPixel>& energy_grid, std::size_t rows, std::size_t cols) {
    SeamResult result;
    result.success = false;
    if (energy_grid.size() != rows * cols || rows == 0 || cols == 0) {
        result.error = "Invalid energy grid dimensions";
        return result;
    }
    constexpr float kMaskCost = 1e9f;
    std::vector<float> dp(rows * cols);
    std::vector<int> parent(rows * cols, -1);
    for (std::size_t c = 0; c < cols; ++c) {
        const auto& px = energy_grid[c];
        dp[c] = px.masked ? kMaskCost : px.energy;
    }
    for (std::size_t r = 1; r < rows; ++r) {
        for (std::size_t c = 0; c < cols; ++c) {
            float best = std::numeric_limits<float>::infinity();
            int best_c = static_cast<int>(c);
            for (int dc = -1; dc <= 1; ++dc) {
                int pc = static_cast<int>(c) + dc;
                if (pc < 0 || pc >= static_cast<int>(cols)) continue;
                float prev = dp[(r - 1) * cols + pc];
                if (prev < best) {
                    best = prev;
                    best_c = pc;
                }
            }
            const auto& px = energy_grid[r * cols + c];
            float cost = px.masked ? kMaskCost : px.energy;
            dp[r * cols + c] = best + cost;
            parent[r * cols + c] = best_c;
        }
    }
    std::size_t min_col = 0;
    float min_val = std::numeric_limits<float>::infinity();
    for (std::size_t c = 0; c < cols; ++c) {
        float v = dp[(rows - 1) * cols + c];
        if (v < min_val) {
            min_val = v;
            min_col = c;
        }
    }
    result.seam_x.resize(rows);
    result.seam_x[rows - 1] = static_cast<int>(min_col);
    for (int r = static_cast<int>(rows) - 2; r >= 0; --r) {
        int next_c = result.seam_x[r + 1];
        result.seam_x[r] = parent[(r + 1) * cols + next_c];
    }
    result.total_energy = min_val;
    result.success = true;
    return result;
}

static void test_seam_simd_matches_scalar_reference() {
    // Sizes chosen to exercise: single column, sub-vector-width, exactly one
    // AVX2 block (8) / NEON block (4), one block plus remainder, and a large
    // multi-block grid -- boundary handling around block edges is exactly
    // where an off-by-one in the SIMD path would show up.
    std::mt19937 rng(1234);
    std::uniform_real_distribution<float> energy_dist(0.f, 1.f);
    std::uniform_real_distribution<float> mask_roll(0.f, 1.f);

    for (std::size_t cols : {1u, 2u, 3u, 7u, 8u, 9u, 10u, 17u, 64u, 257u}) {
        for (std::size_t rows : {1u, 2u, 5u}) {
            std::vector<SeamPixel> grid(rows * cols);
            for (auto& px : grid) {
                px.energy = energy_dist(rng);
                px.masked = mask_roll(rng) < 0.1f;  // scatter some masked cells
            }
            SeamResult simd_result = solve_seam(grid, rows, cols);
            SeamResult scalar_result = solve_seam_reference_scalar(grid, rows, cols);

            assert(simd_result.success == scalar_result.success);
            if (scalar_result.success) {
                assert(simd_result.seam_x == scalar_result.seam_x);
                assert(simd_result.total_energy == scalar_result.total_energy);
            }
        }
    }
    std::printf("[PASS] test_seam_simd_matches_scalar_reference\n");
}
#endif  // HIE_ENABLE_SIMD_SEAM

// ─── Seam Routing Tests ───────────────────────────────────────────────────────

static void test_seam_basic() {
    // 3×3 grid — seam should prefer the zero-energy column (col 1)
    std::vector<SeamPixel> grid = {
        {1.f, false}, {0.f, false}, {1.f, false},
        {1.f, false}, {0.f, false}, {1.f, false},
        {1.f, false}, {0.f, false}, {1.f, false},
    };
    SeamResult r = solve_seam(grid, 3, 3);
    assert(r.success);
    for (int x : r.seam_x) {
        assert(x == 1 && "Seam should follow the zero-energy column");
    }
    std::printf("[PASS] test_seam_basic\n");
}

static void test_seam_masked_barrier() {
    // 3×3: mask column 1 at row 1 — seam must go around it
    std::vector<SeamPixel> grid = {
        {0.f, false}, {0.f, false}, {0.f, false},
        {1.f, false}, {1.f, true},  {1.f, false},  // col 1 masked
        {0.f, false}, {0.f, false}, {0.f, false},
    };
    SeamResult r = solve_seam(grid, 3, 3);
    assert(r.success);
    // Row 1 seam must NOT be at column 1 (masked)
    assert(r.seam_x[1] != 1 && "Seam must avoid masked character pixel");
    std::printf("[PASS] test_seam_masked_barrier\n");
}

// ─── GNC-TLS Alignment Tests ──────────────────────────────────────────────────

static void test_alignment_pure_translation() {
    // Pure translation: tx=10, ty=-5, scale=1
    std::vector<Correspondence> corrs;
    for (int i = 0; i < 10; ++i) {
        Correspondence c;
        c.src_x = static_cast<float>(i * 20);
        c.src_y = static_cast<float>(i * 10);
        c.dst_x = c.src_x + 10.f;
        c.dst_y = c.src_y - 5.f;
        corrs.push_back(c);
    }
    AlignmentResult r = solve_alignment_gnc(corrs);
    assert(r.success);
    assert(std::abs(r.model.scale - 1.f) < 0.05f && "Scale should be ~1");
    assert(std::abs(r.model.tx - 10.f) < 1.f     && "tx should be ~10");
    assert(std::abs(r.model.ty - (-5.f)) < 1.f   && "ty should be ~-5");
    std::printf("[PASS] test_alignment_pure_translation (tx=%.2f ty=%.2f s=%.4f)\n",
                r.model.tx, r.model.ty, r.model.scale);
}

static void test_alignment_with_outliers() {
    std::vector<Correspondence> corrs;
    for (int i = 0; i < 20; ++i) {
        Correspondence c;
        c.src_x = static_cast<float>(i * 15);
        c.src_y = static_cast<float>(i * 8);
        c.dst_x = c.src_x * 1.1f + 5.f;
        c.dst_y = c.src_y * 1.1f + 3.f;
        corrs.push_back(c);
    }
    // Add 4 gross outliers
    for (int i = 0; i < 4; ++i) {
        Correspondence c{100.f * i, 50.f * i, 9999.f, -9999.f};
        corrs.push_back(c);
    }
    AlignmentResult r = solve_alignment_gnc(corrs, 12, 5.f);
    assert(r.success);
    assert(r.inlier_count >= 18 && "GNC should reject the 4 outliers");
    std::printf("[PASS] test_alignment_with_outliers (inliers=%u)\n", r.inlier_count);
}

// ─── Color Harmonization Tests ────────────────────────────────────────────────

static void test_color_harmonization_identity() {
    LayerColorStats src{50.f, 0.f, 0.f, 20.f, 5.f, 5.f};
    LayerColorStats tgt{50.f, 0.f, 0.f, 20.f, 5.f, 5.f};
    auto r = solve_color_harmonization(src, tgt);
    assert(r.success);
    assert(std::abs(r.alpha_l - 1.f) < 1e-4f);
    assert(std::abs(r.beta_l)        < 1e-4f);
    std::printf("[PASS] test_color_harmonization_identity\n");
}

// Regression test for the clamp_beta sequencing bug: `hi` must be recomputed
// after the low-bound correction, not read from a value computed with the
// pre-correction beta. Uses alpha > 1 so both bounds engage. With alpha=2 on
// a 100-wide range, no single shift can satisfy both bounds (scaled width
// 200 > range width 100), so the low bound is expected to stay violated —
// what this asserts is that the *high* bound (checked second, the one the
// stale-`hi` bug corrupted) ends up exactly satisfied, not overshot.
static void test_color_harmonization_clamp_beta_sequencing() {
    LayerColorStats src{40.f, 1.f, 2.f, 10.f, 5.f, 5.f};
    LayerColorStats tgt{60.f, 3.f, -2.f, 20.f, 15.f, 10.f};
    auto r = solve_color_harmonization(src, tgt);
    assert(r.success);

    assert(std::abs(r.alpha_l - 2.f) < 1e-4f);
    float hi_l = r.alpha_l * 100.f + r.beta_l;
    assert(hi_l <= 100.f + 1e-3f && "high bound must be satisfied post-clamp, not stale-hi overshot");
    assert(std::abs(r.beta_l - (-100.f)) < 1e-3f && "buggy sequencing produced -80 instead of -100");

    assert(std::abs(r.alpha_a - 3.f) < 1e-4f);
    float hi_a = r.alpha_a * 127.f + r.beta_a;
    assert(hi_a <= 127.f + 1e-3f && "high bound must be satisfied post-clamp, not stale-hi overshot");

    std::printf("[PASS] test_color_harmonization_clamp_beta_sequencing\n");
}

// ─── PSO Tests ────────────────────────────────────────────────────────────────

static void test_pso_sphere() {
    // Minimise f(x) = x[0]^2 + x[1]^2 (minimum at 0,0)
    auto obj = [](const std::vector<float>& x) {
        return x[0] * x[0] + x[1] * x[1];
    };
    std::vector<ParamBound> bounds = {{-10.f, 10.f}, {-10.f, 10.f}};
    PSOConfig cfg;
    cfg.n_particles = 20;
    cfg.max_iter    = 200;
    auto r = pso_solve(obj, bounds, cfg);
    assert(r.best_fitness < 0.1f && "PSO should find near-zero minimum");
    std::printf("[PASS] test_pso_sphere (fitness=%.6f)\n", r.best_fitness);
}

// ─── DE Tests ─────────────────────────────────────────────────────────────────

static void test_de_rosenbrock() {
    // Rosenbrock: f(x,y) = (1-x)^2 + 100*(y-x^2)^2. Minimum at (1,1).
    auto obj = [](const std::vector<float>& x) {
        float a = 1.f - x[0];
        float b = x[1] - x[0] * x[0];
        return a * a + 100.f * b * b;
    };
    std::vector<ParamBound> bounds = {{-2.f, 2.f}, {-2.f, 2.f}};
    DEConfig cfg;
    cfg.popsize  = 20;
    cfg.max_iter = 500;
    auto r = de_solve(obj, bounds, cfg);
    assert(r.best_fitness < 0.5f && "DE should converge near Rosenbrock minimum");
    std::printf("[PASS] test_de_rosenbrock (fitness=%.6f)\n", r.best_fitness);
}

// ─── Seeding & Iteration Callback Tests ──────────────────────────────────────

static float sphere2(const std::vector<float>& x) {
    return x[0] * x[0] + x[1] * x[1];
}

static void test_pso_seed_replays_identically() {
    const std::vector<ParamBound> bounds = {{-10.f, 10.f}, {-10.f, 10.f}};
    PSOConfig cfg;
    cfg.n_particles = 12;
    cfg.max_iter    = 30;
    cfg.seed        = 42;
    auto a = pso_solve(sphere2, bounds, cfg);

    PSOConfig unseeded = cfg;
    unseeded.seed = -1;
    (void)pso_solve(sphere2, bounds, unseeded);  // must not perturb the seeded stream

    auto b = pso_solve(sphere2, bounds, cfg);
    assert(a.best_params == b.best_params && "same seed must replay bit-identically");
    assert(a.best_fitness == b.best_fitness);
    assert(a.iterations_run == b.iterations_run);

    cfg.seed = 43;
    assert(pso_solve(sphere2, bounds, cfg).best_params != a.best_params);
    cfg.seed = 42 + (std::int64_t{1} << 32);  // high bits must matter too
    assert(pso_solve(sphere2, bounds, cfg).best_params != a.best_params);
    std::printf("[PASS] test_pso_seed_replays_identically\n");
}

static void test_de_seed_replays_identically() {
    const std::vector<ParamBound> bounds = {{-10.f, 10.f}, {-10.f, 10.f}};
    DEConfig cfg;
    cfg.popsize  = 6;
    cfg.max_iter = 30;
    cfg.seed     = 7;
    auto a = de_solve(sphere2, bounds, cfg);

    DEConfig unseeded = cfg;
    unseeded.seed = -1;
    (void)de_solve(sphere2, bounds, unseeded);

    auto b = de_solve(sphere2, bounds, cfg);
    assert(a.best_params == b.best_params && "same seed must replay bit-identically");
    assert(a.best_fitness == b.best_fitness);
    assert(a.iterations_run == b.iterations_run);

    cfg.seed = 8;
    assert(de_solve(sphere2, bounds, cfg).best_params != a.best_params);
    std::printf("[PASS] test_de_seed_replays_identically\n");
}

template <typename Config, typename Solve>
static void check_on_iteration_stops_early(Solve solve, const char* name) {
    const std::vector<ParamBound> bounds = {{-10.f, 10.f}, {-10.f, 10.f}};
    Config cfg;
    cfg.max_iter = 100;
    cfg.seed     = 3;
    std::uint32_t seen = 0;
    float last_best = std::numeric_limits<float>::infinity();
    cfg.on_iteration = [&](std::uint32_t iter, float best, const std::vector<float>& params) {
        assert(iter == seen + 1);
        assert(best <= last_best);
        assert(params.size() == 2U);
        seen = iter;
        last_best = best;
        return iter == 3;
    };
    auto r = solve(sphere2, bounds, cfg);
    assert(r.cancelled && !r.converged);
    assert(r.iterations_run == 3U && seen == 3U);
    assert(r.best_fitness == last_best);

    cfg.max_iter = 0;
    cfg.on_iteration = nullptr;
    auto none = solve(sphere2, bounds, cfg);
    assert(none.iterations_run == 0U && !none.cancelled);
    std::printf("[PASS] test_%s_on_iteration_stops_early\n", name);
}

// ─── Render Graph Tests ───────────────────────────────────────────────────────

static void test_render_graph_topo_order() {
    Document doc;
    doc.document_id = "test-doc";

    Layer layer;
    layer.id   = "layer-0";
    layer.name = "Base";

    ModifierNode n1; n1.id = "node-A"; n1.type = "matting";
    ModifierNode n2; n2.id = "node-B"; n2.type = "superres";
    layer.modifiers = {n1, n2};
    doc.layers.push_back(layer);

    ModifierEdge edge; edge.source = "node-A"; edge.target = "node-B";
    doc.modifier_edges.push_back(edge);

    RenderGraph graph;
    graph.build(doc);

    auto order = graph.topological_order();
    assert(order.size() == 2);
    assert(order[0] == "node-A");
    assert(order[1] == "node-B");

    std::printf("[PASS] test_render_graph_topo_order\n");
}

static void test_render_graph_evaluate() {
    Document doc;
    doc.document_id = "test-doc-2";

    // Add one frame so evaluation can proceed
    Frame f; f.index = 0; f.asset_id = "asset-1"; f.timestamp_ms = 0.0;
    doc.frame_sequence.frames.push_back(f);

    Layer layer;
    layer.id = "layer-0";
    ModifierNode node; node.id = "node-X"; node.type = "curve";
    layer.modifiers = {node};
    doc.layers.push_back(layer);

    RenderGraph graph;
    graph.build(doc);

    int tile_count = 0;
    graph.evaluate(0, [&](const RenderTile&, const std::string&) {
        ++tile_count;
    });

    assert(tile_count > 0 && "Should emit at least one tile on first evaluation");
    assert(graph.is_clean()  && "Graph should be clean after full evaluation");

    // Second evaluation: no dirty tiles → no callbacks
    int second_count = 0;
    graph.evaluate(0, [&](const RenderTile&, const std::string&) { ++second_count; });
    assert(second_count == 0 && "Second evaluation should skip cache-valid nodes");

    std::printf("[PASS] test_render_graph_evaluate\n");
}

// ─── Main ─────────────────────────────────────────────────────────────────────

int main() {
    std::printf("=== HIE Solver Unit Tests ===\n");

    test_greet_and_document();
    test_seam_basic();
    test_seam_masked_barrier();
#if defined(HIE_ENABLE_SIMD_SEAM)
    test_seam_simd_matches_scalar_reference();
#endif
    test_alignment_pure_translation();
    test_alignment_with_outliers();
    test_color_harmonization_identity();
    test_color_harmonization_clamp_beta_sequencing();
    test_pso_sphere();
    test_de_rosenbrock();
    test_pso_seed_replays_identically();
    test_de_seed_replays_identically();
    check_on_iteration_stops_early<PSOConfig>(
        [](const ObjectiveFn& f, const std::vector<ParamBound>& b, const PSOConfig& c) { return pso_solve(f, b, c); },
        "pso");
    check_on_iteration_stops_early<DEConfig>(
        [](const ObjectiveFn& f, const std::vector<ParamBound>& b, const DEConfig& c) { return de_solve(f, b, c); },
        "de");
    test_render_graph_topo_order();
    test_render_graph_evaluate();

    std::printf("=== All tests passed ===\n");
    return 0;
}
