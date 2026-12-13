# Roadmap 04: Middleware and Qt Host Integration

> **Status:** Qt host complete. Tauri command wiring is frozen with the rest of `frontend/` (2026-11-02). Tracking: Image-Toolkit #1052.

## Executive Summary

`middleware/src/hie/` connects the C++ solvers to models, policies, jobs, and pipelines. The desktop host is PySide6: `HieTab` in `gui/src/legacy/hie_gui/hie_tab.py`, embedded as `editor.hybrid` and runnable standalone. The shared IPC envelope is `middleware/src/hie/ipc.py`. New Tauri features are not in scope.

## Layout

- **Models, policies, jobs, pipeline:** `middleware/src/hie/{models,policies,jobs,pipeline}/`. `PipelineSession` owns proposals and restoration.
- **IPC:** `middleware/src/hie/ipc.py` and `ipc_service.py`. Methods: `open_media`, `export_document`, `notify`, `list_capabilities`, `preview_policy`, `accept_proposal`, `submit_restoration`. There is no IPC `reject` method. The Qt host rejects a proposal through `PipelineSession.reject`.
- **Binding:** `middleware/src/hie/logic_bridge/solvers.py` calls `backend.hie`.
- **Embedded tab:** `gui.src.tabs.HieEditorTab`, an alias of `HieTab`, registered as `editor.hybrid`.
- **Standalone:** `python -m gui.src.legacy.hie_gui.main` (optional `--image PATH`).
- **Frozen React embed:** `frontend/src/tabs/editor/HieEditorTab.tsx`. Not extended.

## Delivery

| Phase | Milestone | Status | Delivered |
|---|---|:---:|---|
| **4.1** | `backend.hie` bridge | Done | `middleware/src/hie/logic_bridge/` |
| **4.2** | Models, policies, jobs, pipeline | Done | `middleware/src/hie/{models,policies,jobs,pipeline}/` and `PipelineSession` |
| **4.3** | Embedded PySide6 tab | Done | `HieTab` / `HieEditorTab`; open image; toolbar, status, sidebar |
| **4.4** | Standalone runner | Done | `python -m gui.src.legacy.hie_gui.main` |
| **4.5** | Tauri / React shell | Frozen | Embed remains under `frontend/src/tabs/editor/`. No new Tauri work. |
| **4.6** | Host pipeline IPC | Done on Qt; Tauri frozen | Python service and `PipelineSession` wiring are in. Tauri Rust commands for the newer methods are not being added. |
| **4.7** | UI ownership | Done | Editor UI lives in this repo under `gui/src/legacy/hie_gui/`, not a submodule. |
| **4.8** | Flat source layout | Done | Current paths are `middleware/src/hie/` and `gui/src/legacy/hie_gui/`. `HieEditorTab` is an alias of `HieTab`. |
| **4.9** | Accessibility and job progress | Done on Qt | Shortcuts, accessible names, and tab order in `HieTab`. Restoration progress is polled off a `QTimer` into a progress bar; Esc cancels. |

## Qt host behavior (#1052)

The same restoration operation is queued from the embedded tab and from the standalone window. The job runs on a `JobHandle` worker. The tab polls progress, shows it on the progress bar, and stays on the Qt event loop. Cancel and Esc stop the job. Failures stay on the status line. A masked inpaint asks for a mask and for edit permission before it starts. Closing the preview, or opening another document, drops the preview without writing it back unless the user accepts a proposal.

Covered by `gui/test/legacy/hie_gui/test_hie_tab.py` and `gui/test/legacy/hie_gui/test_gui_main.py`.
