"""Native thread budget for one GIF job, and the ordered frame thread pool (#1157, #1163).

With ``workers`` > 1 the parent scales and indexes ``workers`` frames at once, so each frame
gets ``cores // workers`` BLAS and OpenCV threads. Decode and encode pool processes get one
native thread each. Without the caps every frame thread starts a full BLAS pool and the
machine oversubscribes.

threadpoolctl caps BLAS/OpenMP libraries already loaded. It is installed with the venv but not
declared in pyproject; without it only OpenCV and the environment variables are capped.
"""

from __future__ import annotations

import contextlib
import os
import sys
import threading
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, TypeVar

_T = TypeVar("_T")
_R = TypeVar("_R")

# Read by libraries that load after the cap, such as numpy in a fresh spawn child.
_THREAD_ENV = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENCV_NUM_THREADS")

_LOCK = threading.Lock()
_ACTIVE: list[int] = []
_LIMITER: Any = None
_CV2_ORIGINAL: int | None = None
_CONTROLLER: Any = None


def _controller() -> Any:
    """One threadpoolctl controller per process: building it walks every loaded library."""
    global _CONTROLLER
    if _CONTROLLER is None:
        try:
            from threadpoolctl import ThreadpoolController
        except ImportError:
            return None
        _CONTROLLER = ThreadpoolController()
    return _CONTROLLER


def _cv2(import_it: bool) -> Any:
    if not import_it:
        return sys.modules.get("cv2")
    try:
        import cv2
    except ImportError:
        return None
    return cv2


def limit_native_threads(count: int = 1) -> None:
    """Pool initializer: cap this process's native thread pools for good."""
    for key in _THREAD_ENV:
        os.environ[key] = str(int(count))
    cv2 = _cv2(import_it=True)
    if cv2 is not None:
        cv2.setNumThreads(int(count))
    torch = sys.modules.get("torch")
    if torch is not None:
        with contextlib.suppress(Exception):
            torch.set_num_threads(int(count))
    controller = _controller()
    if controller is not None:
        # The limiter keeps its limits until restored; a pool child never restores.
        controller.limit(limits=int(count))


def native_thread_report() -> dict[str, Any]:
    """Thread counts in this process. A picklable probe for pool tests."""
    report: dict[str, Any] = {"blas": [], "cv2": None}
    with contextlib.suppress(ImportError):
        from threadpoolctl import threadpool_info

        report["blas"] = [int(info["num_threads"]) for info in threadpool_info()]
    cv2 = _cv2(import_it=False)
    if cv2 is not None:
        report["cv2"] = int(cv2.getNumThreads())
    return report


def frame_thread_budget(workers: int) -> int:
    """Native threads for each of ``workers`` frame threads."""
    return max(1, (os.cpu_count() or 1) // max(1, int(workers)))


def _apply_locked(limit: int | None) -> None:
    global _LIMITER
    if _LIMITER is not None:
        _LIMITER.restore_original_limits()
        _LIMITER = None
    cv2 = _cv2(import_it=False)
    if limit is None:
        if cv2 is not None and _CV2_ORIGINAL is not None:
            cv2.setNumThreads(_CV2_ORIGINAL)
        return
    if cv2 is not None:
        cv2.setNumThreads(limit)
    controller = _controller()
    if controller is not None:
        _LIMITER = controller.limit(limits=limit)


@contextlib.contextmanager
def job_thread_limits(workers: int) -> Iterator[None]:
    """Cap the parent's native threads to ``cores // workers`` for one job, then restore.

    ``workers`` <= 1 changes nothing. Concurrent jobs share the tightest cap; the
    original limits come back when the last one ends.
    """
    global _CV2_ORIGINAL
    if int(workers) <= 1:
        yield
        return
    budget = frame_thread_budget(workers)
    with _LOCK:
        if not _ACTIVE:
            cv2 = _cv2(import_it=False)
            _CV2_ORIGINAL = int(cv2.getNumThreads()) if cv2 is not None else None
        _ACTIVE.append(budget)
        _apply_locked(min(_ACTIVE))
    try:
        yield
    finally:
        with _LOCK:
            _ACTIVE.remove(budget)
            _apply_locked(min(_ACTIVE) if _ACTIVE else None)


def ordered_map(fn: Callable[[_T], _R], items: Iterable[_T], workers: int) -> Iterator[_R]:
    """Yield ``fn(item)`` in input order with at most ``workers`` calls running.

    Items are pulled on the calling thread, so a decode generator never crosses threads.
    ``workers`` <= 1 runs inline. The first call also runs inline, so per-clip caches and
    notes an algorithm stores in its opts are built once, not raced. Close the generator (``contextlib.closing``) on cancel or
    error: that cancels queued calls and joins the threads.
    """
    if int(workers) <= 1:
        for item in items:
            yield fn(item)
        return
    source = iter(items)
    for item in source:
        yield fn(item)
        break
    pending: deque[Future] = deque()
    pool = ThreadPoolExecutor(max_workers=int(workers), thread_name_prefix="gif-frame")

    def fill() -> None:
        while len(pending) < int(workers):
            try:
                item = next(source)
            except StopIteration:
                return
            pending.append(pool.submit(fn, item))

    try:
        fill()
        while pending:
            result = pending.popleft().result()
            fill()
            yield result
    finally:
        for future in pending:
            future.cancel()
        pool.shutdown(wait=True, cancel_futures=True)


__all__ = [
    "frame_thread_budget",
    "job_thread_limits",
    "limit_native_threads",
    "native_thread_report",
    "ordered_map",
]
