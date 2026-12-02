# GIF upscaling (`services/media/gif_upscale`)

| Field | Value |
|---|---|
| **Capability ID** | `gif_upscale` (Qt Sampler sub-tab; no sidecar capability) |
| **Service Package** | `middleware/src/services/media/gif_upscale/` |
| **Frontend View** | `gui/src/tabs/core/sampler_subtab/` (Qt) |
| **Contract Schema** | `contracts/CONTRACTS.sha256` |
| **Contract SHA-256** | `9fe77d2de0e32c92dfddbdf87c37a1f78a2aa550494a3394c78ad951fd387f08` |

## Overview

Sampler GIF and still resize goes through `middleware/src/services/media/gif_upscale/`. The registry records a license for each backend and does not block on it. This tree is a private tool (Harbinger, 2026-10-30). A public release needs another license check before shipping APISR or the AGPL/GPL encoders.

Weights use the device setting `gif_upscale.weights_policy`:

| Value | Behavior |
|---|---|
| `on_demand` | Default. Download a weight when that backend runs, then keep it in the user cache. |
| `prefetch_all` | Download every registered weight up front. |
| `offline` | Use only files already in the cache. Never open a network connection. |

Every download is checked against the registry SHA-256. The cache is `~/.cache/image-toolkit/gif-upscale/` (override with `IMAGE_TOOLKIT_GIF_UPSCALE_CACHE`). Weight files are not committed.

| Backend | SPDX | Redistribution | Source checked 2026-10-30 |
|---|---|---|---|
| Real-ESRGAN | BSD-3-Clause | ok | xinntao/Real-ESRGAN `LICENSE` |
| Real-CUGAN | MIT | ok | bilibili/ailab `Real-CUGAN/LICENSE` |
| waifu2x | MIT | ok | nagadomi/waifu2x `LICENSE` |
| APISR | GPL-3.0-only | private-use | README: GPL-3.0 and academic use only |
| Anime4K | MIT | ok | bloc97/Anime4K repository license |
| AnimeSR | Apache-2.0 | ok | TencentARC/AnimeSR `LICENSE` header |
| SeedVR2 | Apache-2.0 | ok | ByteDance-Seed/SeedVR README |
| FlashVSR | Apache-2.0 | ok | OpenImagingLab/FlashVSR repository license |
| DOVE | Apache-2.0 | ok | zhengchen1999/DOVE repository license |
| gifski | AGPL-3.0-only | private-use | ImageOptim/gifski |
| libimagequant | GPL-3.0-or-later | private-use | ImageOptim/libimagequant `COPYRIGHT` |
| Classical scalers | MIT | ok | code in this repository |

## Public Surface

- **Pipeline (`pipeline.py`):** `resample_gif(input_path, output_path, params)`, `resample_still(input_path, output_path, params)`.
- **Registry (`registry.py`):** `register_algorithm`, `load_backends`, `get_algorithm`, `list_algorithms`.
- **Weights (`policy.py`):** `weights_policy`, `cache_dir`, `ensure_weight`, `WeightUnavailable`.
- **Licenses (`licenses.py`):** `LicenseRecord`, `shipping_allowed`.
- **Qt caller:** `gui/src/helpers/core/sampler_worker.py` runs the pipeline off the GUI thread.

## Contract & Routing

- **JSON Schema:** none. The Sampler calls the Python pipeline directly; there is no sidecar method, so the row above pins the contract manifest total.
- **Events:** progress goes through the worker's Qt signals, not EventHub.

## Accessibility & Known Gaps

- **Keyboard parity:** not audited for this module.
- **Known gaps:** APNG, animated WebP, MP4, video input, and batch folders are roadmap-only. See `docs/moon/roadmaps/new_features.md` §4.22.

## Verification

```bash
source .venv/bin/activate
pytest middleware/test/services/test_gif_upscale_core.py middleware/test/services/test_gif_upscale_job_settings.py middleware/test/services/gif_upscale -q
python middleware/validation/check_docs_freshness.py
```
