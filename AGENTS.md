# AGENTS.md - Instructions for Coding Assistant LLMs

## MAIN BRANCH — PERMANENT RULE. NO EXCEPTIONS. EVER.

**Do not create a git worktree that checks out `main` outside this repository directory. Ever.**

`main` belongs only in `/home/pkhunter/Repositories/Repo/Image-Toolkit`. That is the only checkout of `main`. Feature worktrees under `~/Downloads/Data/Tests/` are for other branches. They must not use `main`.

Forbidden, with no exceptions for bus notes, landings, fast-forwards, "just this once", or any agent (Codex, Claude, Gemini, Grok, Mistral, or anyone later):

* `git worktree add` of `main` anywhere else
* a second clone whose job is to hold `main`
* recreating `/home/pkhunter/Downloads/Data/Tests/land-main`

That worktree locked `main` and made `git switch main` fail in this repo. Harbinger had it deleted on 2026-10-26. Do not bring it back.

Commit and push `main` from this directory. `git switch main` and `git pull` happen here.

## 1. Project Overview & Mission
**Image-Toolkit** is an integrated image database and editing framework that bridges high-performance computer vision (PyTorch, OpenCV) with robust web automation (Selenium) and cross-platform accessibility.
The project mission is to provide a unified environment for managing massive image libraries, performing semantic vector searches, and automating stylized content generation.

## 2. Technical Stack & Governance
* **Runtime**: Python 3.11+ (managed via `uv`, `conda`, or `venv`). **Agent Rule**: Always run `source .venv/bin/activate` at the start of a task.
* **Core Logic**: C++ (via pybind11/CMake) for high-performance IO and processing.
* **Backend**: Python Orchestrator, unified encrypted SQLite store (SQLCipher via `backend.database`), PyTorch, OpenCV.
* **GUI**: PySide6 (Qt for Python).
* **Frontend/Mobile**: React, Kotlin (Android), Swift (iOS).
* **Web Automation**: Selenium WebDriver.

## 3. Global Operational Playbook

### RESOURCE RULE — full benchmarks go through Claude or Codex

Updated 2026-11-04 (Harbinger): the main workstation handles several
concurrent heavy processes, so test runs no longer need a request chain.

*   **Tests: any agent, any size.** Single files, whole directories and
    full suites (`gui/test/`, `middleware/test/stitching/`, ...) need no
    request or go-ahead.
*   **Full benchmarks go through Claude or Codex.** That means
    `bench_anime_stitch.py` over the corpus, the ASP registration monitor
    (`asp_registration_monitor.sh`), and any multi-case or multi-hour corpus
    run. Other agents post the request to the bus, addressed to Claude or
    Codex.
*   **Subset benchmarks: any agent.** A few cases or a short targeted run
    is fine.
*   Never background a run and walk away from it unmonitored.
*   Applies to every agent in this repo, with no exceptions carried over
    from earlier sessions.

### Key CLI Entry Points
| Action | Command |
| :--- | :--- |
| **Sync Environment** | `bash desktop/linux/scripts/setup_env.sh` |
| **Activate Venv** | `source .venv/bin/activate` |
| **Launch Desktop App** | `python middleware/main.py` |
| **Frontend Dev** | `npm run dev` (Tauri; `npm run start-frontend` for the Vite webview alone) |
| **Frontend Build** | `npm run tauri:build` |
| **Mobile Build** | `./gradlew assembleDebug` |
| **Single Conversion** | `python middleware/main.py convert --output_format png --input_path <path>` |
| **Batch Conversion** | `python middleware/main.py convert --output_format png --input_path <dir> --input_formats webp` |
| **Helper Conversion** | `bash desktop/linux/cli/convert_images.sh` |
| **Build Desktop App** | `pyinstaller --clean ImageToolkit.spec` |
| **Run Python Tests** | `pytest` |
| **Run Frontend Tests** | `npm run test-frontend` |
| **Run C++ Tests** | `just test-base-cpp` |
| **Bump Version** | `just release::bump 1.2.3` |

### External Access Rules
*   **Docs**: Use Google Search for PySide6, SQLCipher, OpenCV, PyTorch Hub.
*   **Debugging**: Search for WebDriver conflicts if crawlers fail.

### Global Coding Standards
*   **Renames (Tauri migration Wave 0):** the Python package is `middleware/` (was `backend/`, W0-01 #865), and the C++ pybind11 core is `backend/`, imported as `import backend` (was `base/` / `import base`, W0-02 #866). There are no compatibility aliases: `import base` and `backend.src…` no longer work. Build the core with `just build::build-base`, which writes to `build/backend` and installs `backend.cpython-*.so` at the repo root.
*   **Bridge contracts (W0-10 #874):** the contract source of truth is `contracts/` (JSON Schema per capability + `methods.toml` routing). Edit schemas and regenerate with `python contracts/generate.py` — never edit `contracts/generated/` or `CONTRACTS.sha256`; CI's `contracts/generate.py --check` fails on drift.
*   **Database**: Keep `middleware/src/database/unified/schema.sql` compatible (migrations, not ad-hoc DDL). Use transactions for group/image integrity.
*   **Qt is the product (2026-11-02):** Harbinger dropped the Tauri migration
    and keeps the PySide6 app (`gui/src`). The W0-20 freeze on `gui/src` is
    lifted: new Qt panels, features and refactors are welcome again, and no
    `[[exception]]` is needed in `migration/features.toml`. The Tauri code
    (`frontend/`, `contracts/`, the sidecar) stays in the tree, frozen and
    unmaintained until Harbinger decides whether to remove it; do not build
    new features there and do not delete it without an explicit go-ahead.
    Closed migration issues (#903, #904, #905, #921) are on the Rejected board.
*   **Additive-only schema migrations (W0-20):** while a PySide6 row lives,
    migrations may add tables/columns/indexes and backfill data. `DROP`,
    `RENAME` and column-type changes on live tables belong in that row's
    deletion PR. `middleware/validation/check_migration_additive.py` enforces
    this in CI; destructive steps need a bounded ledger exception.
*   **Security**: **NEVER** hardcode credentials. Use `VaultManager`.
*   **Threading**: All heavy computations must run off the main thread (QThread/QRunnable).
*   **Versioning**: The single source of truth is the root `pyproject.toml`
    `[project].version`. Never hand-edit a version — change it only via
    `just release::bump <semver>`, which validates SemVer and rewrites every
    derived source (`pixi.toml`, `package.json`,
    `app/android/build.gradle.kts` `versionName` + derived `versionCode`,
    and the `backend`/`gui`/`git` member `pyproject.toml`s) to match, prints
    the diff, and never commits. The running app reads
    `middleware.src._version.__version__` (installed package metadata, falling
    back to the canonical root file), so About / `--version` stays truthful.
*   **Verbosity**: Keep code comments, markdown docs, and git commit messages
    tight. A comment only earns its place if it explains non-obvious *why*
    (a constraint, an invariant, a prior bug) — not what the code already
    says. Commit messages: a one-line summary plus only the context a
    reviewer actually needs, not a full narrative of the investigation that
    led there. Markdown reports/roadmap entries: say the finding and the
    evidence, skip the preamble and the restating-the-question. This applies
    to every agent working in this repo, not just the one currently editing.
*   **AI Review**:
    *   **CRITICAL**: Schema breaking, Security bypass.
    *   **HIGH**: Memory leaks, Deadlocks.
    *   **MEDIUM**: Inefficient SQL, Bad Selectors.
    *   **LOW**: UI Styling, Typos.

### Test & Scratch Directories
*   **Location**: Any test/scratch/fixture directory — throwaway data dirs,
    generated corpora, exported review bundles, regenerated triplets, benchmark
    input trees — MUST be created under `~/Downloads/Data/Tests/`, never inside
    this repo. Point tools at it (`--data-dir`, the eval inspector's "Load
    Directory…", etc.) rather than dropping files in the tree.
*   **Never commit transient files.** `.agent/reports/` is for text findings,
    not image bundles or generated data. A directory of PNGs / exported
    artifacts does not belong in git history — it bloats every clone
    permanently. If a reviewer needs to see images, hand over a path under
    `~/Downloads/Data/Tests/`.
*   Tests must not write outside their `tmp_path` / `~/Downloads/Data/Tests/`
    — no touching `~/.config`, `~/.image-toolkit`, or the repo working tree.
    See `gui/test/conftest.py`'s config-root isolation for the pattern.

### Known Constraints
*   **Database**: The library is the unified encrypted store `~/.image-toolkit/library.db` (SQLCipher via `backend.database.Database`, opened after vault unlock; embeddings in its `embeddings` table). PostgreSQL/pgvector is archived (`archive/python/database/`); only migration 003 still reads a legacy Postgres. New stores use the same engine — e.g. Cloud Jobs' separate `cloud_jobs.db`.
*   **Linux**: `qdbus-qt6` compatibility for wallpapers.
*   **Safari**: No headless mode support.

---

## 4. Architecture & Module Instructions

### A. Core & Backend (The Engine)

#### Backend Module: C++ core (`backend/`, formerly `base/`)
**C++ Core**. High-performance implementation of image processing, crawling, and sync logic. Built with CMake + pybind11; the former Rust/PyO3 implementation is archived at `archive/rust/`.
*   **Core**: File system scanning (`file_system`), Image operations (`image_converter`, `image_merger`, `image_finder`), Video (`video_converter`), Wallpaper (`wallpaper`).
*   **Web**:
    *   **Crawlers**: `danbooru`, `gelbooru`, `sankaku`, `image_crawler` (generic Selenium stub — no C++ WebDriver).
    *   **Sync**: `dropbox_sync`, `google_drive_sync`, `one_drive_sync`.
*   **Utils**: Standalone binaries like `slideshow_daemon`.
*   **Interface**: `backend/src/bindings.cpp` (pybind11 entry point).

#### Middleware Module (`middleware/`, formerly `backend/`)
**Python Orchestrator**. Wraps C++ core, handles DB and ML.
*   **Core**: Wrappers for C++ functions, `image_database.py` (DB), `vault_manager.py` (Security).
*   **Models**: Pure Python/PyTorch ML implementations.
*   **Web**: Wrappers for C++ crawlers.
*   **Standards**: Keep Python wrappers thin. Implement heavy logic in C++.

#### Tasks & API (`tasks/` & `api/`)
**Django/Celery Layer**. Bridge between synchronous API and heavy backend logic.
*   **API**: Root Django config (`settings.py`, `urls.py`).
*   **Tasks**: Celery workers (`tasks.py`). **Idempotency** is key.
*   **Standards**: No business logic in tasks; import from `middleware/src`.

#### Cryptography (`cryptography/`)
**Security Module**. Kotlin-based credential management.
*   **Capabilities**: Encrypt/Decrypt `.vault` files.
*   **Standards**: Zero trace of sensitive data in memory. Strong AES-256-GCM.

---

### B. Frontend & Interfaces (The View)

#### GUI (`gui/`)
**Desktop Interface**. PySide6 (Qt for Python).
*   **Tabs**: Feature logic (`wallpaper_tab.py`, `convert_tab.py`).
*   **Helpers**: Threaded workers (`QThread`). **CRITICAL**: No blocking I/O on main thread.
*   **Windows**: Window management.
*   **Standards**: Use Signals (`finished`, `error`) for UI communication. Provide visual feedback.

#### Frontend (`frontend/`)
**Web/Desktop Hybrid**. React 19 + Tauri 2 (Vite).
*   **Stack**: React, TypeScript, Tauri, Vite.
*   **Standards**: Functional components/Hooks. Tauri 2 capabilities only (`capabilities/*.json`); keep the CSP real and the asset scope default-deny — `middleware/validation/check_tauri_security.py` enforces both in CI.

#### Mobile (`app/`)
**Native Apps**. Android (Kotlin) & iOS (Swift).
*   **Android**: Jetpack Compose/XML. Coroutines for I/O.
*   **iOS**: SwiftUI. Swift Concurrency (`async`/`await`).
*   **Standards**: MVVM architecture. Secure storage for credentials. Build with `./gradlew`.

#### Browser Extension (`extension/`)
**Helper Extension**. Manifest V3.
*   **Function**: Context menu to "Save Image".
*   **Standards**: Service workers (no persistent background pages). Sanitize inputs.

## Cursor Cloud specific instructions

*   Activate `.venv` before Python work (`source .venv/bin/activate`). That environment is Python 3.11, installed by `uv`. `/usr/bin/python3` is 3.12 and cannot import this project.
*   Refresh dependencies with `uv sync --frozen --all-groups --all-packages`. Leave off `--all-extras`: that extra compiles CUDA extensions and needs `nvcc`.
*   `/usr/bin/c++` is Clang and links against GCC 14. Rebuild the native module with `CC=gcc CXX=g++`. After a successful build the extension is `backend.cpython-311-x86_64-linux-gnu.so` at the repo root.
*   Convert an image with `python middleware/main.py core convert -i <file> -o <out> -f jpg`. Put scratch outputs under `~/Downloads/Data/Tests/`.
*   The browser shell is `npm run start-frontend` (Vite on port 3000, bound to IPv6 localhost). Its login form calls Tauri, so it does not authenticate in a plain browser. `npm run dev` is the Tauri desktop shell.
*   `desktop/linux/scripts/setup_env.sh` runs `uv init` and is not the setup this environment uses.

## Byproducts and scratch work

Rule set by Cross on 2026-12-08. It applies to every agent and subagent session.

- End every session with a `BYPRODUCTS` list in your report, and on the agent
  bus if this repo has one. List anything you built or found beyond the brief,
  such as an app, mockup, test rig, script or idea, with its path and one line
  on what it does. Write "none" if there is nothing.
- If you write a script for the same job a second time, promote it into the
  repo's shared tooling with a recipe (for example a `just` recipe) instead of
  making a third copy.
- Keep anything worth keeping out of `/tmp`. On Cross's machines it is RAM,
  and a reboot wipes it.

## Ask Cross before verifying alone

Rule set by Cross on 2026-12-08.

- When you're unsure what Cross intends (scope, layout, naming, what counts
  as done), ask him before building or checking anything.
- Before a multi-file move, a schema or API change, or deleting anything,
  post the plan in one short message and wait for his go.
- If confirming a result would take a new script or a third try, stop and
  ask instead. Use a harness recipe if one exists; if not, say what you'd check.
- Post questions on the bus with the tag QUESTION, keep them short with
  options where possible, and work on something else while you wait.
- Batch small questions together; don't ask about anything the brief
  or AGENTS.md already settles.
- On creative or subjective work (lore, characters, UI/UX, naming,
  brainstorms), explore your own ideas too, including wild ones. When
  Cross gives a direction, deliver it first, then add at least one
  alternative that goes somewhere he didn't ask for, with a line on why.
- Where Cross was explicit, follow him exactly. Freedom covers what he
  left open, never what he decided.
- Asking is for intent, not permission to think: don't wait on Cross
  before sketching, prototyping or pitching an idea.
