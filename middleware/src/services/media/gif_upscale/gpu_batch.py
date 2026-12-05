"""GPU batch Lanczos3-dering scale + on-device Bayer dither and nearest-palette indexing (#1155).

Device leases come from the process shared lease (``comfy_matrix.gpu_lease``) unless
the caller injects an arbiter. The shared lease learns the device table on first use.
A private arbiter is the fallback when that import fails, and tests inject their own.
Batch size comes from free VRAM at acquire time. Scaled frames stay on the GPU through
ordered Bayer dithering and palette lookup (exact BLAS ``addmm`` for ``quality="exact"``,
7-bit ``128^3`` LUT for ``"balanced"``/``"fast"``). Only ``uint8`` palette indices are
downloaded. A missing GPU or a refused lease falls back to CPU with an explicit reason
(D12, D13, D16). Another process is not a lease holder here; only the free-VRAM probe
sees it.
"""

from __future__ import annotations

import contextlib
import gc
import sys
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import numpy as np

from middleware.src.core.gpu_lease_arbiter import (
    GpuLeaseArbiter,
    cuda_device_table,
    profile_from_env,
    release_unused_cuda_blocks,
)
from middleware.src.services.media.gif_upscale.classical._resize import (
    _LANCZOS_DERING,
    _OPAQUE_ALPHA,
    _WINDOW_UNFIT,
    _clip_plan,
    _dering_strength,
    _ensure_sgemm,
    _lanczos_quality,
    lanczos_kernel,
    note_dering,
)
from middleware.src.services.media.gif_upscale.palette_index import (
    _bayer_grid,
    _normalize_quality,
    build_palette_lut,
)

_FIXED_OVERHEAD_GB = 0.35
_SAFETY_FACTOR = 2.0
_VRAM_UTILIZATION = 0.70
_EXACT_INDEX_CHUNK = 262144
# Device tensors owned by one session. close() drops every name so the
# caching allocator can return those blocks.
_SESSION_TENSORS = (
    "wx_t",
    "wy_t",
    "src_x_t",
    "src_y_t",
    "x_index_t",
    "x_weight_t",
    "x_valid_t",
    "y_index_t",
    "y_weight_t",
    "y_valid_t",
    "_bayer_t",
    "_pal_t",
    "_half_t",
    "_lut_t",
)


def _load_shared_gif_lease() -> GpuLeaseArbiter:
    from middleware.src.comfy_matrix import gpu_lease

    return gpu_lease


def resolve_gif_arbiter(
    table: Sequence[Mapping[str, object]],
    *,
    allow_devices: tuple[int, ...] | None = None,
    shared_loader: Callable[[], GpuLeaseArbiter] | None = None,
) -> tuple[GpuLeaseArbiter, str]:
    """Return ``(arbiter, source)`` with source ``shared`` or ``standalone``.

    ``shared_loader`` defaults to the process lease. A loader that raises, or
    that does not return an arbiter, selects a private arbiter so tests and a
    broken import still run. The private arbiter is not the process lease and
    does not exclude other in-process jobs; the finish note says so.
    """
    loader = shared_loader if shared_loader is not None else _load_shared_gif_lease
    loaded: GpuLeaseArbiter | None
    try:
        loaded = loader()
    except Exception:
        loaded = None
    if isinstance(loaded, GpuLeaseArbiter):
        # A legacy holder makes this return False. Callers still acquire on
        # this same object, so the refusal names that holder.
        loaded.ensure_device_table(table)
        return loaded, "shared"
    return (
        GpuLeaseArbiter(
            profile=profile_from_env(),
            devices=tuple(table),
            allow_devices=allow_devices,
            empty_cache=release_unused_cuda_blocks,
        ),
        "standalone",
    )


# Sessions that finished ``__init__`` and have not closed. The cuBLAS clear is
# process-wide, so a second open session means it must not run.
_open_sessions = 0
_open_sessions_lock = threading.Lock()


def _retain_open_session() -> None:
    global _open_sessions
    with _open_sessions_lock:
        _open_sessions += 1


def _release_open_session() -> None:
    global _open_sessions
    with _open_sessions_lock:
        _open_sessions = max(0, _open_sessions - 1)


def _another_session_is_open() -> bool:
    with _open_sessions_lock:
        return _open_sessions > 0


def _clear_cublas_workspace(torch: Any) -> None:
    """Drop cuBLAS workspaces. ``empty_cache`` does not free them.

    PyTorch 2.9 keeps one process-wide map from ``(handle, stream)`` to the
    workspace (``clearCublasWorkspaces`` in ``CublasHandlePool.cpp``). Clearing
    it while another thread is inside cuBLAS drops that thread's workspace.
    Callers must already have decided that no other admitted work is running.
    """
    clear = getattr(getattr(torch, "_C", None), "_cuda_clearCublasWorkspaces", None)
    if not callable(clear):
        return
    with contextlib.suppress(Exception):
        clear()


def _lease_has_other_holder(arbiter: GpuLeaseArbiter, owner: str, device_index: int | None) -> bool:
    held = arbiter.snapshot().held_devices
    if held:
        return any(held_owner != owner or device_index is None or index != device_index for index, held_owner in held)
    return arbiter.owner not in (None, owner)


def _other_gpu_work(arbiter: GpuLeaseArbiter, owner: str, device_index: int | None) -> bool:
    """True when a cuBLAS clear could hit someone besides this closing session."""
    if _another_session_is_open():
        return True
    if _lease_has_other_holder(arbiter, owner, device_index):
        return True
    try:
        from middleware.src.comfy_matrix import gpu_lease
    except Exception:
        return True
    if gpu_lease is arbiter:
        return False
    return _lease_has_other_holder(gpu_lease, owner, None)


def _drop_traceback_locals(exc: BaseException) -> None:
    """Drop locals in frames the exception still owns.

    A frame that is still executing (the handler, or this function) is left
    alone. ``frame.clear`` raises on a frame that is executing. The stack
    text stays; the batch tensors do not.
    """
    live: set[int] = set()
    frame = sys._getframe()
    while frame is not None:
        live.add(id(frame))
        frame = frame.f_back
    tb = exc.__traceback__
    while tb is not None:
        if id(tb.tb_frame) not in live:
            tb.tb_frame.clear()
        tb = tb.tb_next
    gc.collect()


def _flush_allocator(arbiter: GpuLeaseArbiter, torch: Any, owner: str, device_index: int | None) -> None:
    if torch is not None and not _other_gpu_work(arbiter, owner, device_index):
        _clear_cublas_workspace(torch)
    hook = getattr(arbiter, "release_cached_memory", None)
    if callable(hook):
        with contextlib.suppress(Exception):
            hook()


def _job_allow(params: Mapping[str, Any]) -> tuple[int, ...] | None:
    raw = params.get("allow_devices")
    if not isinstance(raw, (list, tuple)) or not raw:
        return None
    return tuple(int(index) for index in raw)


def _note_lease(opts: dict[str, Any], source: str) -> None:
    opts["_gpu_lease"] = source
    if source != "standalone":
        return
    note = "Shared GPU lease is unavailable; using a standalone lease"
    previous = opts.get("_gpu_fallback")
    opts["_gpu_fallback"] = f"{previous}; {note}" if isinstance(previous, str) and previous else note


def compute_gpu_batch_size(
    free_gb: float,
    src_h: int,
    src_w: int,
    dst_h: int,
    dst_w: int,
    *,
    quality: str = "balanced",
    vram_cap_gb: float | None = None,
    min_batch: int = 1,
    max_batch: int = 64,
) -> int:
    """Compute a safe frame batch size from available VRAM at job start."""
    usable_gb = float(free_gb)
    if vram_cap_gb is not None and vram_cap_gb > 0:
        usable_gb = min(usable_gb, float(vram_cap_gb))
    budget_bytes = max(0.0, (usable_gb * _VRAM_UTILIZATION - _FIXED_OVERHEAD_GB)) * (1024**3)
    if budget_bytes <= 0:
        return max(1, int(min_batch))
    src_pixels = max(1, int(src_h) * int(src_w))
    dst_pixels = max(1, int(dst_h) * int(dst_w))
    mid_pixels = max(1, int(src_h) * int(dst_w))
    # Source uint8 + premul float32 + 6x6 pool bounds + horizontal intermediate + dst float32/int64/uint8
    per_frame_bytes = (
        src_pixels * (4 + 16 + 36) + mid_pixels * 16 + dst_pixels * (16 + 16 + 16 + 8 + 1)
    ) * _SAFETY_FACTOR
    if _normalize_quality(quality) == "exact":
        per_frame_bytes += dst_pixels * 4
    batch = int(budget_bytes // max(1.0, per_frame_bytes))
    return max(int(min_batch), min(int(max_batch), batch))


class GpuResampleSession:
    """Holds one leased CUDA device and cached resample + palette tensors for a clip."""

    def __init__(
        self,
        *,
        arbiter: GpuLeaseArbiter,
        owner: str,
        device_index: int,
        free_gb: float,
        src_h: int,
        src_w: int,
        dst_h: int,
        dst_w: int,
        opts: dict[str, Any],
        algorithm_id: str = _LANCZOS_DERING,
        batch_size: int | None = None,
    ) -> None:
        import torch

        self._torch = torch
        self.arbiter = arbiter
        self.owner = owner
        self.device_index = int(device_index)
        self.device = torch.device(f"cuda:{self.device_index}")
        self.free_gb = float(free_gb)
        self.src_h = int(src_h)
        self.src_w = int(src_w)
        self.dst_h = int(dst_h)
        self.dst_w = int(dst_w)
        self.opts = opts
        self.algorithm_id = algorithm_id
        self._closed = False
        self._counted = False

        kernel = lanczos_kernel(3.0)
        self.plan = _clip_plan(opts, algorithm_id, self.src_h, self.src_w, self.dst_h, self.dst_w, 3.0, kernel)
        _ensure_sgemm(self.plan)
        self.quality = _lanczos_quality(opts, algorithm_id, self.src_h, self.src_w, self.dst_h, self.dst_w)
        self.window_ok = (
            bool(self.plan["window"])
            and self.dst_w >= self.src_w
            and self.dst_h >= self.src_h
            and self.quality != "exact"
        )
        self.strength: float | None = _dering_strength(opts) if self.quality == "fast" else None
        note_dering(
            opts,
            self.quality,
            self.dst_w < self.src_w or self.dst_h < self.src_h,
            None if self.plan["window"] else _WINDOW_UNFIT,
        )

        params = opts.get("params") if isinstance(opts.get("params"), dict) else {}
        vram_cap = params.get("vram_cap_gb")
        cap_val = float(vram_cap) if isinstance(vram_cap, (int, float)) and vram_cap > 0 else None
        self.batch_size = (
            int(batch_size)
            if batch_size is not None and batch_size >= 1
            else compute_gpu_batch_size(
                self.free_gb,
                self.src_h,
                self.src_w,
                self.dst_h,
                self.dst_w,
                quality=self.quality,
                vram_cap_gb=cap_val,
            )
        )

        # Upload separable weight matrices and coordinate maps once per clip
        self.wx_t = torch.from_numpy(np.ascontiguousarray(self.plan["wx"], dtype=np.float32)).to(self.device)
        self.wy_t = torch.from_numpy(np.ascontiguousarray(self.plan["wy"], dtype=np.float32)).to(self.device)
        src_x_np = (
            np.floor((np.arange(self.dst_w, dtype=np.float64) + 0.5) * (self.src_w / self.dst_w) - 0.5).astype(np.int64)
            + 1
        )
        src_y_np = (
            np.floor((np.arange(self.dst_h, dtype=np.float64) + 0.5) * (self.src_h / self.dst_h) - 0.5).astype(np.int64)
            + 1
        )
        self.src_x_t = torch.from_numpy(src_x_np).to(self.device)
        self.src_y_t = torch.from_numpy(src_y_np).to(self.device)

        x_index, x_weight, x_valid = self.plan["x"]
        y_index, y_weight, y_valid = self.plan["y"]
        self.x_index_t = torch.from_numpy(np.ascontiguousarray(x_index, dtype=np.int64)).to(self.device)
        self.x_weight_t = torch.from_numpy(np.ascontiguousarray(x_weight, dtype=np.float32)).to(self.device)
        self.x_valid_t = torch.from_numpy(np.ascontiguousarray(x_valid, dtype=bool)).to(self.device)
        self.y_index_t = torch.from_numpy(np.ascontiguousarray(y_index, dtype=np.int64)).to(self.device)
        self.y_weight_t = torch.from_numpy(np.ascontiguousarray(y_weight, dtype=np.float32)).to(self.device)
        self.y_valid_t = torch.from_numpy(np.ascontiguousarray(y_valid, dtype=bool)).to(self.device)

        # Palette & dither state (populated by prepare_palette)
        self._bayer_t = None
        self._pal_t = None
        self._half_t = None
        self._lut_t = None
        self._transparent = True
        self._dither = "ordered"
        self._index_quality = self.quality

        self._update_opts_metadata()
        _retain_open_session()
        self._counted = True

    @property
    def device_name(self) -> str:
        return f"cuda:{self.device_index}"

    @property
    def scale_path(self) -> str:
        idx_tag = "exact" if _normalize_quality(self._index_quality) == "exact" else "lut"
        if not self.window_ok:
            return f"gpu-taps-mask-{idx_tag}"
        if self.strength is not None:
            return f"gpu-sgemm-strength-{idx_tag}"
        return f"gpu-sgemm-{idx_tag}"

    def _update_opts_metadata(self) -> None:
        self.opts["_device"] = self.device_name
        self.opts["_scale_path"] = self.scale_path

    def prepare_palette(
        self,
        palette: np.ndarray,
        *,
        transparent: bool,
        dither: str = "ordered",
        quality: str | None = None,
    ) -> None:
        """Upload palette, Bayer dither grid, and 7-bit LUT (for balanced/fast) to the GPU."""
        torch = self._torch
        self._transparent = bool(transparent)
        self._dither = str(dither or "ordered").strip().lower()
        self._index_quality = _normalize_quality(quality if quality is not None else self.quality)
        active = np.ascontiguousarray(palette[1:] if self._transparent else palette, dtype=np.float32)
        if self._dither == "ordered":
            self._bayer_t = torch.from_numpy(_bayer_grid(self.dst_h, self.dst_w)).to(self.device)
        else:
            self._bayer_t = None
        if self._index_quality == "exact":
            self._pal_t = torch.from_numpy(active).to(self.device)
            self._half_t = np.float32(0.5) * (self._pal_t**2).sum(dim=1)
            self._lut_t = None
        else:
            lut_np = build_palette_lut(active)
            self._lut_t = torch.from_numpy(lut_np).to(self.device)
            self._pal_t = None
            self._half_t = None
        self._update_opts_metadata()

    def _scale_tensors(self, frames: Sequence[np.ndarray]):
        """Scale a batch of RGBA frames on GPU and return ``(rgb_f32_0_1, alpha_f32_0_1)`` of shape ``(B, H, W, 3)`` and ``(B, H, W)``."""
        torch = self._torch
        import torch.nn.functional as F

        stacked = np.ascontiguousarray(np.stack(frames, axis=0))
        if stacked.dtype == np.uint8:
            x = torch.from_numpy(stacked).to(self.device, non_blocking=True).to(torch.float32) * np.float32(1.0 / 255.0)
        else:
            x = torch.from_numpy(stacked.astype(np.float32, copy=False)).to(self.device, non_blocking=True)

        batch_len = x.shape[0]
        alpha_min = float(x[..., 3].min().item())
        all_opaque = alpha_min >= _OPAQUE_ALPHA

        if self.window_ok and all_opaque:
            src_rgb = x[..., :3].permute(0, 3, 1, 2).contiguous()
            out_rgb = torch.matmul(self.wy_t, torch.matmul(src_rgb, self.wx_t))
            if self.strength is None or self.strength > 0.0:
                padded = F.pad(src_rgb, (3, 3, 3, 3), mode="replicate")
                hi = F.max_pool2d(padded, kernel_size=6, stride=1)
                lo = -F.max_pool2d(-padded, kernel_size=6, stride=1)
                hi_dst = hi[:, :, self.src_y_t[:, None], self.src_x_t[None, :]]
                lo_dst = lo[:, :, self.src_y_t[:, None], self.src_x_t[None, :]]
                if self.strength is None or self.strength >= 1.0:
                    out_rgb = torch.clamp(out_rgb, lo_dst, hi_dst)
                else:
                    clamped = torch.clamp(out_rgb, lo_dst, hi_dst)
                    out_rgb = out_rgb + (clamped - out_rgb) * float(self.strength)
            rgb_hwc = torch.clamp(out_rgb.permute(0, 2, 3, 1), 0.0, 1.0)
            alpha_hw = torch.ones((batch_len, self.dst_h, self.dst_w), dtype=torch.float32, device=self.device)
            return rgb_hwc, alpha_hw

        # Premultiply alpha for translucent frames or masked-tap exact/downscale path
        alpha = x[..., 3:4]
        premul = torch.cat([x[..., :3] * alpha, alpha], dim=-1)  # (B, src_h, src_w, 4)
        premul_chw = premul.permute(0, 3, 1, 2).contiguous()  # (B, 4, src_h, src_w)
        filtered_chw = torch.matmul(self.wy_t, torch.matmul(premul_chw, self.wx_t))  # (B, 4, dst_h, dst_w)

        if self.window_ok:
            if self.strength is None or self.strength > 0.0:
                src_rgb = premul_chw[:, :3]
                padded = F.pad(src_rgb, (3, 3, 3, 3), mode="replicate")
                hi = F.max_pool2d(padded, kernel_size=6, stride=1)
                lo = -F.max_pool2d(-padded, kernel_size=6, stride=1)
                hi_dst = hi[:, :, self.src_y_t[:, None], self.src_x_t[None, :]]
                lo_dst = lo[:, :, self.src_y_t[:, None], self.src_x_t[None, :]]
                rgb_part = filtered_chw[:, :3]
                if self.strength is None or self.strength >= 1.0:
                    filtered_chw[:, :3] = torch.clamp(rgb_part, lo_dst, hi_dst)
                else:
                    clamped = torch.clamp(rgb_part, lo_dst, hi_dst)
                    filtered_chw[:, :3] = rgb_part + (clamped - rgb_part) * float(self.strength)
        else:
            # Exact / downscale / non-window masked 6-tap neighborhood range on GPU
            src_rgb = premul_chw[:, :3]  # (B, 3, src_h, src_w)
            vlo = torch.full(
                (batch_len, 3, self.dst_h, self.src_w), float("inf"), dtype=torch.float32, device=self.device
            )
            vhi = torch.full(
                (batch_len, 3, self.dst_h, self.src_w), float("-inf"), dtype=torch.float32, device=self.device
            )
            for tap in range(self.y_index_t.shape[0]):
                valid_y = self.y_valid_t[tap]
                if not bool(valid_y.any().item()):
                    continue
                rows = src_rgb[:, :, self.y_index_t[tap], :]
                mask_y = valid_y[None, None, :, None]
                vlo = torch.where(mask_y, torch.minimum(vlo, rows), vlo)
                vhi = torch.where(mask_y, torch.maximum(vhi, rows), vhi)
            lo_dst = torch.full(
                (batch_len, 3, self.dst_h, self.dst_w), float("inf"), dtype=torch.float32, device=self.device
            )
            hi_dst = torch.full(
                (batch_len, 3, self.dst_h, self.dst_w), float("-inf"), dtype=torch.float32, device=self.device
            )
            for tap in range(self.x_index_t.shape[0]):
                valid_x = self.x_valid_t[tap]
                if not bool(valid_x.any().item()):
                    continue
                cols_lo = vlo[:, :, :, self.x_index_t[tap]]
                cols_hi = vhi[:, :, :, self.x_index_t[tap]]
                mask_x = valid_x[None, None, None, :]
                lo_dst = torch.where(mask_x, torch.minimum(lo_dst, cols_lo), lo_dst)
                hi_dst = torch.where(mask_x, torch.maximum(hi_dst, cols_hi), hi_dst)
            filtered_chw[:, :3] = torch.clamp(filtered_chw[:, :3], lo_dst, hi_dst)

        filtered = filtered_chw.permute(0, 2, 3, 1)  # (B, dst_h, dst_w, 4)
        raw_a = filtered[..., 3]
        safe_a = torch.where(raw_a > 1e-6, raw_a, torch.ones_like(raw_a))
        out_rgb = torch.where(
            raw_a[..., None] > 1e-6,
            filtered[..., :3] / safe_a[..., None],
            torch.zeros_like(filtered[..., :3]),
        )
        out_rgb = torch.clamp(out_rgb, 0.0, 1.0)
        out_a = torch.clamp(raw_a, 0.0, 1.0)
        return out_rgb, out_a

    def scale_batch_float(self, frames: Sequence[np.ndarray]) -> list[np.ndarray]:
        """Scale a batch of frames on GPU and return float32 ``[0, 1]`` RGBA arrays."""
        if not frames:
            return []
        torch = self._torch
        with torch.no_grad():
            rgb, alpha = self._scale_tensors(frames)
            rgba = torch.cat([rgb, alpha[..., None]], dim=-1).cpu().numpy()
        return [rgba[i] for i in range(rgba.shape[0])]

    def scale_batch_uint8(self, frames: Sequence[np.ndarray]) -> list[np.ndarray]:
        """Scale a batch of frames on GPU and return ``uint8`` RGBA arrays (4x less DtoH PCIe traffic)."""
        if not frames:
            return []
        torch = self._torch
        with torch.no_grad():
            rgb, alpha = self._scale_tensors(frames)
            rgba_u8 = torch.clamp(torch.round(torch.cat([rgb, alpha[..., None]], dim=-1) * 255.0), 0.0, 255.0).to(
                torch.uint8
            )
            arr = rgba_u8.cpu().numpy()
        return [arr[i] for i in range(arr.shape[0])]

    def _index_tensors(self, rgb_u8_f32, alpha_u8_f32):
        """Run on-device Bayer dither and nearest-palette indexing, returning ``(B, dst_h, dst_w)`` uint8 tensor."""
        torch = self._torch
        batch_len = rgb_u8_f32.shape[0]
        adjusted = rgb_u8_f32 + self._bayer_t[None, :, :, None] if self._bayer_t is not None else rgb_u8_f32

        if self._index_quality == "exact":
            assert self._pal_t is not None and self._half_t is not None
            flat = adjusted.reshape(-1, 3)
            chosen = torch.empty(flat.shape[0], dtype=torch.uint8, device=self.device)
            for start in range(0, flat.shape[0], _EXACT_INDEX_CHUNK):
                chunk = flat[start : start + _EXACT_INDEX_CHUNK]
                scores = torch.addmm(self._half_t, chunk, self._pal_t.T, alpha=-1.0)
                # torch.argmin returns the lowest index on ties, matching NumPy argmin.
                chosen[start : start + _EXACT_INDEX_CHUNK] = scores.argmin(dim=1).to(torch.uint8)
            idx = chosen.reshape(batch_len, self.dst_h, self.dst_w)
        else:
            assert self._lut_t is not None
            clamped = torch.clamp(adjusted, 0.0, 255.0)
            q = torch.round(clamped * np.float32(127.0 / 255.0)).to(torch.int64)
            key = (q[..., 0] << 14) | (q[..., 1] << 7) | q[..., 2]
            idx = self._lut_t[key]

        if self._transparent:
            idx = idx + 1
            idx = torch.where(alpha_u8_f32 < 128.0, torch.zeros_like(idx), idx)
        return idx

    def scale_and_index_batch(self, frames: Sequence[np.ndarray]) -> tuple[np.ndarray, float, float]:
        """Scale + clamp + dither + palette-index a batch on GPU, returning ``(uint8_indices, scale_s, index_s)``."""
        torch = self._torch
        with torch.no_grad():
            t0 = time.perf_counter()
            rgb, alpha = self._scale_tensors(frames)
            rgb_u8_f32 = torch.clamp(torch.round(rgb * 255.0), 0.0, 255.0)
            alpha_u8_f32 = torch.clamp(torch.round(alpha * 255.0), 0.0, 255.0)
            torch.cuda.synchronize(self.device)
            scale_s = time.perf_counter() - t0

            t1 = time.perf_counter()
            idx_gpu = self._index_tensors(rgb_u8_f32, alpha_u8_f32)
            idx_cpu = idx_gpu.cpu().numpy()
            index_s = time.perf_counter() - t1
        return idx_cpu, scale_s, index_s

    def index_batch_uint8(self, frames_u8: Sequence[np.ndarray]) -> np.ndarray:
        """Dither and palette-index already-scaled ``uint8`` RGBA frames on the GPU."""
        torch = self._torch
        stacked = np.ascontiguousarray(np.stack(frames_u8, axis=0), dtype=np.uint8)
        with torch.no_grad():
            x = torch.from_numpy(stacked).to(self.device, non_blocking=True).to(torch.float32)
            idx_gpu = self._index_tensors(x[..., :3], x[..., 3])
            return idx_gpu.cpu().numpy()

    def release_cached_memory(self) -> None:
        """Free unused cached blocks through the lease hook without dropping this session.

        Used when a batch is retried smaller. ``close`` drops the session
        tensors first; this only runs the hook.
        """
        if self._closed:
            return
        hook = getattr(self.arbiter, "release_cached_memory", None)
        if callable(hook):
            with contextlib.suppress(Exception):
                hook()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for name in _SESSION_TENSORS:
            if hasattr(self, name):
                setattr(self, name, None)
        if getattr(self, "_counted", False):
            self._counted = False
            _release_open_session()
        # The handler's traceback can still own this call's batch tensors.
        # Drop those locals before the allocator flush, or the blocks stay
        # reserved after close and a second close used to return immediately.
        exc = sys.exception()
        if exc is not None:
            _drop_traceback_locals(exc)
        torch = getattr(self, "_torch", None)
        # The cuBLAS clear is process-wide. Skip it while another session or
        # another lease holder is still in this process. The empty_cache hook
        # only returns unused caching-allocator blocks.
        _flush_allocator(self.arbiter, torch, self.owner, int(self.device_index))
        with contextlib.suppress(Exception):
            self.arbiter.release(self.owner, device=self.device_index)


def acquire_gpu_session(
    *,
    src_h: int,
    src_w: int,
    dst_h: int,
    dst_w: int,
    opts: dict[str, Any],
    algorithm_id: str = _LANCZOS_DERING,
    arbiter: GpuLeaseArbiter | None = None,
    owner: str | None = None,
) -> tuple[GpuResampleSession | None, str | None]:
    """Try to acquire a GPU lease and build a ``GpuResampleSession`` for ``lanczos3-dering``.

    Returns ``(session, None)`` on success, or ``(None, fallback_reason)`` when CPU
    must be used instead.
    """
    if algorithm_id != _LANCZOS_DERING:
        return None, None
    params = opts.get("params") if isinstance(opts.get("params"), dict) else {}
    requested_device = str(params.get("device") or "").strip().lower()
    if requested_device == "cpu":
        opts["_device"] = "cpu"
        return None, None

    try:
        import torch
    except ImportError:
        opts["_device"] = "cpu"
        reason = "PyTorch is not installed; fell back to CPU"
        opts["_gpu_fallback"] = reason
        return None, reason

    if not torch.cuda.is_available():
        opts["_device"] = "cpu"
        reason = "CUDA is unavailable; fell back to CPU"
        opts["_gpu_fallback"] = reason
        return None, reason

    target_device: int | None = None
    if requested_device.startswith("cuda:"):
        tail = requested_device.split(":", 1)[1].strip()
        if tail.isdigit():
            target_device = int(tail)
    elif requested_device.isdigit():
        target_device = int(requested_device)

    explicit = arbiter if isinstance(arbiter, GpuLeaseArbiter) else params.get("gpu_arbiter")
    if isinstance(explicit, GpuLeaseArbiter):
        active_arbiter = explicit
        opts.setdefault("_gpu_lease", "explicit")
    else:
        table = cuda_device_table()
        if not table:
            opts["_device"] = "cpu"
            reason = "No usable CUDA devices found; fell back to CPU"
            opts["_gpu_fallback"] = reason
            return None, reason
        active_arbiter, source = resolve_gif_arbiter(table, allow_devices=_job_allow(params))
        _note_lease(opts, source)

    job_owner = owner or f"gif_upscale_{uuid.uuid4().hex[:8]}"
    # Minimum single-frame estimate so conservative profile can check capacity
    min_est_gb = max(0.25, (src_h * src_w * 56 + dst_h * dst_w * 57) * _SAFETY_FACTOR / (1024**3) + _FIXED_OVERHEAD_GB)
    if not active_arbiter.try_acquire(
        job_owner,
        estimated_gb=min_est_gb,
        kind="generate",
        device=target_device,
        allow_devices=_job_allow(params),
    ):
        opts["_device"] = "cpu"
        reason = f"{active_arbiter.refusal_text()} Fell back to CPU"
        opts["_gpu_fallback"] = reason
        return None, reason

    leased_index = active_arbiter.device_for(job_owner)
    device_index = (
        int(leased_index) if leased_index is not None else (int(target_device) if target_device is not None else 0)
    )
    free_gb = active_arbiter.free_gb(device_index)
    if free_gb is None:
        try:
            free_bytes, _total_bytes = torch.cuda.mem_get_info(device_index)
            free_gb = float(free_bytes) / (1024**3)
        except Exception:
            free_gb = 4.0

    try:
        session = GpuResampleSession(
            arbiter=active_arbiter,
            owner=job_owner,
            device_index=device_index,
            free_gb=free_gb,
            src_h=src_h,
            src_w=src_w,
            dst_h=dst_h,
            dst_w=dst_w,
            opts=opts,
            algorithm_id=algorithm_id,
        )
    except Exception as exc:
        # Copy the handler locals first. The raised ``__init__`` frame holds
        # the partial session, and clearing it must not clear this frame.
        reason = f"GPU init failed ({exc}); fell back to CPU"
        arbiter_ref = active_arbiter
        owner_ref = job_owner
        index_ref = device_index
        torch_ref = torch
        _drop_traceback_locals(exc)
        _flush_allocator(arbiter_ref, torch_ref, owner_ref, index_ref)
        arbiter_ref.release(owner_ref, device=index_ref)
        opts["_device"] = "cpu"
        opts["_gpu_fallback"] = reason
        return None, reason

    return session, None
