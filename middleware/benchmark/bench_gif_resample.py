"""
GIF resample benchmark (#1152 A5): stage times, cold/warm setup, cancel latency, peak RSS/VRAM.

Each arm runs in a fresh subprocess: ``ru_maxrss`` is a process-wide high-water mark, and "cold"
only means something in a new process.

Arms
----
resample  ``pipeline.resample_gif`` twice in one process (cold, then warm), with the import time,
          the per-stage ``result["timings"]`` and the route the pipeline reports.
resize    the registry backend alone, one frame per call: the first call in the process, then one
          shared opts dict (axis plan cached) against a fresh opts dict per frame (plan rebuilt),
          best of three alternating passes.
cancel    a progress callback raises ResampleCancelled after N scaled frames; reports the time from
          the raise until ``resample_gif`` hands it back, and whether the partial file was removed.

Peak reserved VRAM is read only when the pipeline itself imported torch and initialised CUDA, so
the cold numbers do not include a probe's import.

The default input is a small generated GIF. A real or whole-file ``--input`` goes through Codex
with the owner's go-ahead (#1168).

Usage
-----
    python middleware/benchmark/bench_gif_resample.py
    python middleware/benchmark/bench_gif_resample.py --frames 24 --res 160x120 --stream --workers 4
    python middleware/benchmark/bench_gif_resample.py --arms resize --device cpu --save-json out.json
"""

from __future__ import annotations

import argparse
import json
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

# Allow `python middleware/benchmark/bench_gif_resample.py` from any cwd.
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

_SCRATCH_ROOT = Path.home() / "Downloads" / "Data" / "Tests"
ARMS = ("resample", "resize", "cancel")


def make_gif(path: Path, frames: int, width: int, height: int) -> None:
    """Gradient, a moving square and a transparent corner. Every frame differs, so Pillow merges none."""
    yy, xx = np.mgrid[:height, :width]
    palette = np.zeros((256, 3), np.uint8)
    palette[:, 0] = np.arange(256)
    palette[:, 1] = 255 - np.arange(256)
    palette[:, 2] = (np.arange(256) * 7) % 256
    side = max(2, min(width, height) // 4)
    images = []
    for step in range(frames):
        index = ((xx + 2 * yy + step) % 200 + 1).astype(np.uint8)
        index[: height // 4, : width // 4] = 0
        left = (step * 3) % max(1, width - side)
        index[height // 2 : height // 2 + side, left : left + side] = 250
        image = Image.fromarray(index, "P")
        image.putpalette(palette.tobytes())
        images.append(image)
    durations = [40 + 10 * (step % 3) for step in range(frames)]
    images[0].save(
        path,
        format="GIF",
        save_all=True,
        append_images=images[1:],
        duration=durations,
        loop=0,
        transparency=0,
        disposal=2,
        optimize=False,
    )


def build_params(
    *,
    algorithm: str = "lanczos3-dering",
    factor: float = 2.0,
    quality: str = "balanced",
    workers: int = 1,
    device: str = "",
    progress: bool = True,
) -> dict[str, Any]:
    """Request keys set explicitly so stored device settings do not change what is measured."""
    params: dict[str, Any] = {
        "mode": "factor",
        "factor": factor,
        "algorithm": algorithm,
        "quality": quality,
        "workers": workers,
        "palette_mode": "mediancut",
        "dering_strength": 1.0,
    }
    if device:
        params["device"] = device
    if progress:
        # The Qt worker always passes one, which switches the in-memory path to frame-by-frame scaling.
        params["progress"] = lambda _stage, _done, _total: None
    return params


def _maxrss_mib() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def _vram() -> dict[str, Any]:
    torch = sys.modules.get("torch")
    if torch is None:
        return {"vram_peak_mib": None, "vram_note": "torch not imported"}
    if not torch.cuda.is_initialized():
        return {"vram_peak_mib": None, "vram_note": "CUDA not initialised"}
    peak = max(torch.cuda.max_memory_reserved(device) for device in range(torch.cuda.device_count()))
    return {"vram_peak_mib": round(peak / 2**20, 1), "vram_note": "max_memory_reserved over devices"}


def _rounded(timings: dict[str, float]) -> dict[str, float]:
    return {stage: round(float(seconds), 4) for stage, seconds in timings.items()}


def _resample_arm(gif: Path, out_dir: Path, params: dict[str, Any], _cancel_after: int) -> dict[str, Any]:
    from middleware.src.services.media.gif_upscale.pipeline import resample_gif

    row: dict[str, Any] = {}
    for label in ("cold", "warm"):
        output = out_dir / f"resample-{label}.gif"
        started = time.perf_counter()
        result = resample_gif(str(gif), str(output), dict(params))
        elapsed = time.perf_counter() - started
        if not result.get("success"):
            raise RuntimeError(f"resample_gif failed: {result.get('message')}")
        row[label] = {
            "elapsed_s": round(elapsed, 4),
            "timings": _rounded(result["timings"]),
            "path": result["path"],
        }
    return row


def _resize_arm(
    gif: Path, _out_dir: Path, params: dict[str, Any], _cancel_after: int, repeats: int = 3
) -> dict[str, Any]:
    from middleware.src.services.media.gif_upscale.io import decode_gif
    from middleware.src.services.media.gif_upscale.pipeline import _target_size
    from middleware.src.services.media.gif_upscale.registry import get_algorithm

    frames = [frame.astype(np.float32) / 255.0 for frame in decode_gif(str(gif)).frames]
    height, width = frames[0].shape[:2]
    size = _target_size((width, height), params)
    algorithm = str(params.get("algorithm") or "lanczos3-dering")
    backend = get_algorithm(algorithm)
    backend_params = {key: value for key, value in params.items() if key != "progress"}
    scale = size[0] / width
    shared: dict[str, Any] = {"size": size, "params": backend_params}
    started = time.perf_counter()
    backend.upscale([frames[0]], scale, shared)
    first = time.perf_counter() - started
    cached: list[float] = []
    fresh: list[float] = []
    # Alternate the two loops and keep the best pass: one pass on a loaded machine is mostly noise.
    for _ in range(repeats):
        started = time.perf_counter()
        for frame in frames:
            backend.upscale([frame], scale, shared)
        cached.append((time.perf_counter() - started) / len(frames))
        started = time.perf_counter()
        for frame in frames:
            backend.upscale([frame], scale, {"size": size, "params": backend_params})
        fresh.append((time.perf_counter() - started) / len(frames))
    return {
        "algorithm": algorithm,
        "scale_path": shared.get("_scale_path", algorithm),
        "frames": len(frames),
        "size": f"{width}x{height}->{size[0]}x{size[1]}",
        "first_call_ms": round(first * 1000, 3),
        "cached_plan_ms_per_frame": round(min(cached) * 1000, 3),
        "fresh_plan_ms_per_frame": round(min(fresh) * 1000, 3),
    }


def _cancel_arm(gif: Path, out_dir: Path, params: dict[str, Any], cancel_after: int) -> dict[str, Any]:
    from middleware.src.services.media.gif_upscale.base import ResampleCancelled
    from middleware.src.services.media.gif_upscale.pipeline import resample_gif

    output = out_dir / "cancel.gif"
    raised: list[float] = []

    def progress(stage: str, done: int, _total: int) -> None:
        if stage in ("scale", "scale_encode") and done >= cancel_after:
            raised.append(time.perf_counter())
            raise ResampleCancelled("benchmark cancel")

    request = dict(params)
    request["progress"] = progress
    started = time.perf_counter()
    try:
        result = resample_gif(str(gif), str(output), request)
    except ResampleCancelled:
        returned = time.perf_counter()
    else:
        return {"cancelled": False, "note": f"finished before {cancel_after} scaled frames: {result.get('message')}"}
    return {
        "cancelled": True,
        "cancel_after": cancel_after,
        "run_before_cancel_s": round(raised[0] - started, 4),
        "latency_ms": round((returned - raised[0]) * 1000, 3),
        "partial_removed": not output.exists(),
    }


_ARM_FUNCS = {"resample": _resample_arm, "resize": _resize_arm, "cancel": _cancel_arm}


def run_arm(arm: str, gif: Path, out_dir: Path, params: dict[str, Any], *, cancel_after: int = 3) -> dict[str, Any]:
    """One arm in this process. ``main`` calls it from a fresh subprocess per arm."""
    started = time.perf_counter()
    from middleware.src.services.media.gif_upscale import pipeline  # noqa: F401 (timed import)

    row: dict[str, Any] = {"arm": arm, "import_s": round(time.perf_counter() - started, 4)}
    baseline = _maxrss_mib()
    row |= _ARM_FUNCS[arm](gif, out_dir, params, cancel_after)
    row["peak_rss_delta_mib"] = round(_maxrss_mib() - baseline, 2)
    row |= _vram()
    return row


def _child_argv(args: argparse.Namespace, arm: str, gif: Path, out_dir: Path) -> list[str]:
    argv = [sys.executable, str(Path(__file__).resolve()), "--child", arm, "--gif", str(gif), "--out-dir", str(out_dir)]
    argv += ["--factor", str(args.factor), "--algorithm", args.algorithm, "--quality", args.quality]
    argv += ["--workers", str(args.workers), "--device", args.device, "--cancel-after", str(args.cancel_after)]
    if args.stream:
        argv.append("--stream")
    if args.no_progress:
        argv.append("--no-progress")
    return argv


def _run_child(argv: list[str]) -> dict[str, Any]:
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=1800)
    if proc.returncode != 0:
        raise RuntimeError(f"{argv[3]} arm failed: {proc.stderr[-800:]}\n{proc.stdout[-800:]}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _report(rows: list[dict[str, Any]], args: argparse.Namespace, source: str) -> None:
    route = "stream" if args.stream else "in-memory (stream if the clip is large)"
    print(f"\nGIF resample: {source}, {args.algorithm} x{args.factor} {args.quality}, workers {args.workers}, {route}")
    for row in rows:
        memory = f"peak RSS +{row['peak_rss_delta_mib']} MiB, VRAM {row['vram_peak_mib']} ({row['vram_note']})"
        print(f"\n[{row['arm']}] import {row['import_s']}s, {memory}")
        if row["arm"] == "resample":
            for label in ("cold", "warm"):
                run = row[label]
                stages = ", ".join(f"{stage} {seconds:.3f}s" for stage, seconds in run["timings"].items())
                path = ", ".join(f"{key}={value}" for key, value in run["path"].items())
                print(f"  {label:4s} {run['elapsed_s']:.3f}s  ({stages})  [{path}]")
        elif row["arm"] == "resize":
            print(
                f"  {row['algorithm']} {row['size']} via {row['scale_path']}: first call {row['first_call_ms']} ms, "
                f"cached plan {row['cached_plan_ms_per_frame']} ms/frame, fresh plan {row['fresh_plan_ms_per_frame']} ms/frame"
            )
        elif row["cancelled"]:
            print(
                f"  cancel after {row['cancel_after']} frames: returned in {row['latency_ms']} ms, "
                f"partial file removed: {row['partial_removed']}"
            )
        else:
            print(f"  not cancelled: {row['note']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GIF resample timing and memory benchmark")
    parser.add_argument("--input", type=Path, default=None, help="existing GIF; real files need a go-ahead (#1168)")
    parser.add_argument("--frames", type=int, default=12, help="generated frame count")
    parser.add_argument("--res", default="96x64", help="generated frame WxH")
    parser.add_argument("--factor", type=float, default=2.0)
    parser.add_argument("--algorithm", default="lanczos3-dering")
    parser.add_argument("--quality", default="balanced", choices=("exact", "balanced", "fast"))
    parser.add_argument("--workers", type=int, default=1, help="decode/encode processes")
    parser.add_argument("--device", default="", help="'cpu' pins the CPU; empty lets the pipeline lease a GPU")
    parser.add_argument("--stream", action="store_true", help="force the one-frame-at-a-time writer")
    parser.add_argument("--no-progress", action="store_true", help="omit the progress callback the Qt app passes")
    parser.add_argument("--cancel-after", type=int, default=3, help="scaled frames before the cancel arm raises")
    parser.add_argument("--arms", default=",".join(ARMS), help=f"comma-separated subset of {', '.join(ARMS)}")
    parser.add_argument("--iterations", type=int, default=1, help="fresh-process runs per arm")
    parser.add_argument("--save-json", type=Path, default=None)
    parser.add_argument("--child", choices=ARMS, help=argparse.SUPPRESS)
    parser.add_argument("--gif", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--out-dir", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    params = build_params(
        algorithm=args.algorithm,
        factor=args.factor,
        quality=args.quality,
        workers=args.workers,
        device=args.device,
        progress=not args.no_progress,
    )

    if args.child:
        if args.stream:
            from middleware.src.services.media.gif_upscale import encode

            encode.STREAM_RGBA_BYTES = 1
        print(json.dumps(run_arm(args.child, args.gif, args.out_dir, params, cancel_after=args.cancel_after)))
        return 0

    arms = [arm.strip() for arm in args.arms.split(",") if arm.strip()]
    unknown = sorted(set(arms) - set(ARMS))
    if unknown:
        parser.error(f"unknown arms: {', '.join(unknown)}")
    _SCRATCH_ROOT.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="imgtoolkit-gif-resample-bench-", dir=_SCRATCH_ROOT))
    try:
        if args.input:
            gif, source = args.input, str(args.input)
        else:
            width, height = (int(value) for value in args.res.lower().split("x"))
            gif = work / "generated.gif"
            make_gif(gif, args.frames, width, height)
            source = f"generated {args.frames} frames {args.res}"
        rows = [_run_child(_child_argv(args, arm, gif, work)) for _ in range(max(1, args.iterations)) for arm in arms]
        _report(rows, args, source)
        if args.save_json:
            payload = {"suite": "gif_resample", "source": source, "args": vars(args), "rows": rows}
            args.save_json.write_text(json.dumps(payload, indent=2, default=str))
            print(f"\nResults written to {args.save_json}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
