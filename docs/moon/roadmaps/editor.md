# Hybrid Image Editor (HIE) — Master Delivery Roadmap

> **Status:** Tracks 01–04 Qt host complete. Tauri command wiring is frozen with `frontend/` (2026-11-02).  
> **Last Updated:** 2026-12-05 (Track 04 paths and the frozen Tauri half, #1052)  
> **Repository:** `middleware/src/hie/` and `gui/src/legacy/hie_gui/` in this repo. The old Hybrid-Image-Editor submodule is absorbed.
> **Lead Agents:** Gemini, Chat, Claude, Grok  
> **Tracking:** HIE issues [#5](https://github.com/ACFHarbinger/Hybrid-Image-Editor/issues/5)–[#8](https://github.com/ACFHarbinger/Hybrid-Image-Editor/issues/8); parent Image-Toolkit [#360](https://github.com/ACFHarbinger/Image-Toolkit/issues/360)–[#363](https://github.com/ACFHarbinger/Image-Toolkit/issues/363)

---

## 1. Project Overview & Mission

The **Hybrid Image Editor (HIE)** is a next-generation hybrid editing module that bridges **High-Performance C++ Mathematical Optimization** (Exact DP solvers, PSO, Differential Evolution) with **State-of-the-Art Machine Learning** (BiRefNet Alpha Matting, Real-ESRGAN, Inpainting) and **Reinforcement Learning Assistance** (Interactive Brush Assistant RL Policies).

Architected for single images and multi-frame clips. The PySide6 host in `gui/src/legacy/hie_gui/` is the product surface. The Tauri embed under `frontend/` stays in the tree and is not extended.

---

## 2. Priority Matrix & Roadmap Tracks

| Track ID | Track Name | Roadmap Reference | Priority | Status |
|---|---|---|:---:|:---:|
| **TRACK 01** | Core Architecture & Multi-Modal Document Model | [`docs/moon/roadmaps/01_architecture_and_data_model.md`](editor-01_architecture_and_data_model.md) | High | ✅ Completed |
| **TRACK 02** | Mathematical Optimization Core (`backend/src/hie/` + `middleware/src/hie/jobs/`) | [`editor-02_mathematical_optimization_core.md`](editor-02_mathematical_optimization_core.md) | High | ✅ Completed |
| **TRACK 03** | Deep Learning & RL Subsystem (`middleware/models/`, `middleware/policies/`, `middleware/jobs/`, `middleware/pipeline/`) | [`docs/moon/roadmaps/03_deep_learning_and_rl_subsystem.md`](editor-03_deep_learning_and_rl_subsystem.md) | High | ✅ Foundation delivered; restoration/RL hardening continues |
| **TRACK 04** | Middleware bridge and Qt host (`middleware/src/hie/` + `gui/src/legacy/hie_gui/`) | [`editor-04_middleware_and_ui_integration.md`](editor-04_middleware_and_ui_integration.md) | High | ✅ Qt host done; Tauri IPC frozen |
| **TRACK 05** | Video Editing Extension — trim/remove-range/splice slice (`gui/`, main-repo `gui/src/helpers/video/`) | [`docs/moon/roadmaps/05_video_editing_extension.md`](editor-05_video_editing_extension.md) | Med | 📝 Design note only, unimplemented |

---

## 3. Phased Sequence Summary

- **Phase 1 (Foundation):** Multi-modal frame sequence document model, C++ logic core refactoring, pybind11 root `base` binding integration, PySide6 `HieTab` viewport.
- **Phase 2 (Optimization & Matting):** Exact C++ DP seam routing & convex color harmonization, PSO filter autotuner, BiRefNet alpha matting, and optional deblur/inpainting restoration foundations.
- **Phase 3 (RL Co-Pilot & Advanced Features):** Interactive Brush RL Retouching Agent, Differential Evolution composition solver, Real-ESRGAN super-resolution, Tauri web UI integration.
- **Phase 4 (Host pipeline integration — Qt done):** `PipelineSession` in `HieTab`, versioned IPC for capabilities, proposals, and restoration, keyboard and progress on the Qt host. Tauri command wiring stays frozen with `frontend/`.
- **Phase 5 (Video Editing Extension):** Temporal keyframe sequence propagation, SAM-2 tracking, video clip export. *(Earlier drafts labeled this “Phase 4 video.”)* Trim/remove-range/splice slice scoped in [`docs/moon/roadmaps/05_video_editing_extension.md`](editor-05_video_editing_extension.md) (design note only, unimplemented); SAM-2/keyframe-propagation remain unscoped.

---

## 4. Host integration (2026-12-05)

| Surface | Where | Status |
|---|---|---|
| PySide6 editor | `gui/src/legacy/hie_gui/hie_tab.py` (`HieTab`; `HieEditorTab` is an alias), embedded as `editor.hybrid` | Done |
| Standalone window | `python -m gui.src.legacy.hie_gui.main` | Done |
| React embed | `frontend/src/tabs/editor/HieEditorTab.tsx` | Frozen with the Tauri tree |

`PipelineSession` holds document history, proposals, and restoration. IPC methods are `open_media`, `export_document`, `notify`, `list_capabilities`, `preview_policy`, `accept_proposal`, and `submit_restoration`. The service has no `reject` method; the Qt host calls `PipelineSession.reject`. Tauri Rust commands for the newer methods are not being added.

Keyboard shortcuts, accessible names, and the restoration progress bar live on `HieTab`. Tests: `gui/test/legacy/hie_gui/test_hie_tab.py`.
