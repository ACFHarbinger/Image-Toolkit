# GIF upscaling (`services/media/gif_upscale`)

| Field | Value |
|---|---|
| **Capability ID** | `gif_upscale` (Qt Sampler sub-tab; no sidecar capability) |
| **Service Package** | `middleware/src/services/media/gif_upscale/` |
| **Frontend View** | `gui/src/tabs/core/sampler_subtab/` (Qt) |
| **Contract Schema** | `contracts/schemas/capability/convert.json` |
| **Contract SHA-256** | `82c0fdad1c929ea3c222f96b68a6cb546bf2bec811efb3f80d28bbcba2afa779` |

## Overview

Sampler GIF and still resize goes through `middleware/src/services/media/gif_upscale/`. The registry records a license for each backend and does not block on it. This tree is a private tool (Harbinger, 2026-10-30). A public release needs another license check before shipping APISR or the AGPL/GPL encoders.

Weights use the device setting `gif_upscale.weights_policy`:

| Value | Behavior |
|---|---|
| `on_demand` | Default. A backend with a pinned file is listed as available and downloads it the first time it runs, then keeps it in the user cache. |
| `prefetch_all` | The first algorithm listing starts a background thread that downloads every pinned file. Failures are logged; the run still works on demand. |
| `offline` | Use only files already in the cache. Never open a network connection. |

Pinned files live in `weights.py` (filename, URL, SHA-256, size) and are fetched through `policy.ensure_weight`, which checks the SHA-256 and refuses a mismatch. A download times out after 30 s without data, and the Sampler's Cancel stops it between 1 MB chunks or while it waits on a prefetch of the same file. Today that table holds the five Real-ESRGAN files (x4plus, x2plus, general-x4v3, animevideov3, anime-6B) from the xinntao/Real-ESRGAN GitHub releases, and `AnimeSR_v2.pth` for `animesr-4x` from a commit-pinned Hugging Face mirror whose bytes match the official Google Drive file. It also holds the three APISR generators (`apisr-rrdb-2x`, `apisr-rrdb-4x`, `apisr-grl-4x`) from the Kiteretsu77/APISR GitHub releases. GitHub lists no digest for those, so their SHA-256 pins the bytes fetched on 2026-12-02. APISR GRL runs spandrel's GRL class with APISR's `load_grl` settings; the 4x DAT file is not wired. A Hugging Face hub copy is used read-only when its hash matches. Every other neural backend has no pinned download yet: it is available only once its file is in the cache, whatever the policy. The cache is `~/.cache/image-toolkit/gif-upscale/` (override with `IMAGE_TOOLKIT_GIF_UPSCALE_CACHE`). Weight files are not committed.

| Backend | SPDX | Redistribution | Source checked 2026-10-30 |
|---|---|---|---|
| Real-ESRGAN | BSD-3-Clause | ok | xinntao/Real-ESRGAN `LICENSE` |
| Real-CUGAN | MIT | ok | bilibili/ailab `Real-CUGAN/LICENSE` |
| waifu2x | MIT | ok | nagadomi/waifu2x `LICENSE` |
| APISR (`apisr-rrdb-2x`, `apisr-rrdb-4x`, `apisr-grl-4x`) | GPL-3.0-only | private-use | README: GPL-3.0 and academic use only |
| Anime4K | MIT | ok | bloc97/Anime4K repository license |
| AnimeSR | Apache-2.0 | ok | TencentARC/AnimeSR `LICENSE` header |
| SeedVR2 | Apache-2.0 | ok | ByteDance-Seed/SeedVR README |
| FlashVSR | Apache-2.0 | ok | OpenImagingLab/FlashVSR repository license |
| DOVE | Apache-2.0 | ok | zhengchen1999/DOVE repository license |
| gifski | AGPL-3.0-only | private-use | ImageOptim/gifski |
| libimagequant | GPL-3.0-or-later | private-use | ImageOptim/libimagequant `COPYRIGHT` |
| Classical scalers, pixel-art, downscalers | AGPL-3.0-only OR LicenseRef-Image-Toolkit-Commercial | ok | repo `LICENSE` (in-repo code) |
| Pillow kernels (nearest, bilinear, bicubic, lanczos) | MIT-CMU | ok | Pillow `LICENSE`, package metadata |

### Anime backends

VRAM figures are the registry's `vram_mb_estimate`, not measurements. All weights are SHA-256 pinned and follow `weights_policy`.

| Backend ids | Scales | Device | VRAM estimate | Pick it when |
|---|---|---|---|---|
| `anime4k-mode-a`, `-a-lite`, `-a-hq`, `-b`, `-b-hq` | 2x, 4x | CPU | none | No GPU, or a quick preview. Runs the pinned Anime4K v4 GLSL shaders. |
| `waifu2x-upconv7-2x` | 2x | GPU | 600 MB | A small card, with optional denoise 0-3. |
| `waifu2x-cunet-2x` | 2x | GPU | 1500 MB | A sharper 2x than UpConv7, at a higher cost. |
| `realcugan-2x`, `-3x`, `-4x` (with denoise and no-denoise variants) | 2x, 3x, 4x | GPU | 1200-1600 MB | Clean line art, or when 3x is needed. Large frames are tiled. |
| `realesrgan-animevideov3` | 4x | GPU | 600 MB | Fast 4x of anime video frames. |
| `realesrgan-anime-6b` | 4x | GPU | 1500 MB | Anime stills, or short clips where detail matters more than speed. |
| `animesr-4x` | 4x | GPU | 1500 MB | Anime video where frame-to-frame stability matters. It is recurrent, so it gets the whole clip. |

## Public Surface

- **Pipeline (`pipeline.py`):** `resample_gif(input_path, output_path, params)`, `resample_still(input_path, output_path, params)`.
- **Registry (`registry.py`):** `register_algorithm`, `load_backends`, `get_algorithm`, `list_algorithms`.
- **Weights (`policy.py`):** `weights_policy`, `cache_dir`, `ensure_weight`, `WeightUnavailable`.
- **Licenses (`licenses.py`):** `LicenseRecord`, `shipping_allowed`.
- **Qt caller:** `gui/src/helpers/core/sampler_worker.py` runs the pipeline off the GUI thread.
- **Tauri Sampler:** `convert.list_resample_algorithms` lists backends. `gif_upscale.weights_policy` defaults to `on_demand`.

## Contract & Routing

- **JSON Schema:** `contracts/schemas/capability/convert.json` method `convert.list_resample_algorithms`. Unavailable rows carry the registry `available()` reason. `weights_policy` is `on_demand`, `prefetch_all`, or `offline`.
- **Events:** progress goes through the worker's Qt signals, not EventHub. The Tauri media command emits `media-progress`.

## Accessibility & Known Gaps

- **Keyboard parity:** not audited for this module.
- **Known gaps:** APNG, animated WebP, MP4, video input, and batch folders are roadmap-only. See `docs/moon/roadmaps/new_features.md` §4.22.

## Verification

```bash
source .venv/bin/activate
pytest middleware/test/services/test_gif_upscale_core.py middleware/test/services/test_gif_upscale_job_settings.py middleware/test/services/gif_upscale -q
python middleware/validation/check_docs_freshness.py
```
