"""Cross-session diff (A5 / A2's diff subcommand).

diff(a, b) compares two Sessions: event-set deltas (events present in one
but not the other, by (category, event)), per-category count deltas, timing
deltas (whole session and per completed span), orphaned-span deltas, and
worker-collision deltas. Pure and deterministic.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any, Dict, List

from ..model.session import Session

_TOP_SPANS = 10


def _event_key(e: Dict[str, Any]) -> tuple:
    return (e.get("category", "?"), e.get("event", ""))


def _collision_keys(session: Session) -> Counter:
    """Overlapping worker windows keyed by (event, panel) pairs.

    overlapping_windows() labels embed the worker id and timestamps, which
    change every run; only the part before " worker=" is comparable.
    """
    keys: Counter = Counter()
    for label_a, label_b, *_ in session.overlapping_windows():
        pair = sorted(label.split(" worker=", 1)[0] for label in (label_a, label_b))
        keys[" <-> ".join(pair)] += 1
    return keys


def _span_durations(session: Session) -> Dict[str, List[float]]:
    out: Dict[str, List[float]] = defaultdict(list)
    for span in session.spans():
        if span.duration_ms is not None:
            out[f"{span.category}/{span.name}"].append(span.duration_ms)
    return out


def _span_timing(a: Session, b: Session) -> Dict[str, Dict[str, Any]]:
    a_spans, b_spans = _span_durations(a), _span_durations(b)
    out: Dict[str, Dict[str, Any]] = {}
    for key in sorted(set(a_spans) & set(b_spans)):
        a_mean = sum(a_spans[key]) / len(a_spans[key])
        b_mean = sum(b_spans[key]) / len(b_spans[key])
        out[key] = {
            "a_n": len(a_spans[key]),
            "b_n": len(b_spans[key]),
            "a_mean_ms": round(a_mean, 3),
            "b_mean_ms": round(b_mean, 3),
            "delta_ms": round(b_mean - a_mean, 3),
        }
    return out


def diff_sessions(a: Session, b: Session) -> Dict[str, Any]:
    """Compare b against a; returns a serializable diff dict."""
    a_keys = Counter(_event_key(e) for e in a.events)
    b_keys = Counter(_event_key(e) for e in b.events)
    only_a = {k: v for k, v in (a_keys - b_keys).items()}
    only_b = {k: v for k, v in (b_keys - a_keys).items()}

    a_cats = Counter(e.get("category", "?") for e in a.events)
    b_cats = Counter(e.get("category", "?") for e in b.events)
    cat_delta = {
        k: b_cats.get(k, 0) - a_cats.get(k, 0)
        for k in set(a_cats) | set(b_cats)
        if b_cats.get(k, 0) != a_cats.get(k, 0)
    }

    a_orphans = {s.name for s in a.orphaned_spans()}
    b_orphans = {s.name for s in b.orphaned_spans()}
    a_coll = _collision_keys(a)
    b_coll = _collision_keys(b)

    return {
        "a_pid": a.pid,
        "b_pid": b.pid,
        "a_events": len(a.events),
        "b_events": len(b.events),
        "event_count_delta": len(b.events) - len(a.events),
        "only_in_a": {f"{c}/{e}": n for (c, e), n in only_a.items()},
        "only_in_b": {f"{c}/{e}": n for (c, e), n in only_b.items()},
        "category_deltas": cat_delta,
        "timing": {
            "a_start": a.start_time,
            "b_start": b.start_time,
            "a_duration": a.duration,
            "b_duration": b.duration,
            "duration_delta": b.duration - a.duration,
        },
        "span_timing": _span_timing(a, b),
        "orphaned": {
            "a": sorted(a_orphans),
            "b": sorted(b_orphans),
            "new_in_b": sorted(b_orphans - a_orphans),
            "resolved_in_b": sorted(a_orphans - b_orphans),
        },
        "collisions": {
            "a": sum(a_coll.values()),
            "b": sum(b_coll.values()),
            "new_in_b": sorted(set(b_coll) - set(a_coll)),
            "resolved_in_b": sorted(set(a_coll) - set(b_coll)),
        },
    }


def format_diff(diff: Dict[str, Any]) -> str:
    """Human-readable multi-line rendering of diff_sessions()."""
    lines = [
        f"diff pid {diff['a_pid']} -> {diff['b_pid']}",
        f"  events: {diff['a_events']} -> {diff['b_events']} (delta {diff['event_count_delta']:+d})",
        f"  duration: {diff['timing']['a_duration']:.3f}s -> {diff['timing']['b_duration']:.3f}s "
        f"(delta {diff['timing']['duration_delta']:+.3f}s)",
    ]
    if diff["only_in_a"]:
        lines.append("  only in a:")
        for k, n in sorted(diff["only_in_a"].items()):
            lines.append(f"    {k} x{n}")
    if diff["only_in_b"]:
        lines.append("  only in b:")
        for k, n in sorted(diff["only_in_b"].items()):
            lines.append(f"    {k} x{n}")
    if diff["category_deltas"]:
        lines.append("  category deltas:")
        for k, d in sorted(diff["category_deltas"].items()):
            lines.append(f"    {k}: {d:+d}")
    if diff["orphaned"]["new_in_b"]:
        lines.append(f"  new orphaned in b: {', '.join(diff['orphaned']['new_in_b'])}")
    if diff["orphaned"]["resolved_in_b"]:
        lines.append(f"  resolved in b: {', '.join(diff['orphaned']['resolved_in_b'])}")
    coll = diff.get("collisions")
    if coll:
        lines.append(f"  collisions: {coll['a']} -> {coll['b']}")
        for key in coll["new_in_b"]:
            lines.append(f"    new in b: {key}")
        for key in coll["resolved_in_b"]:
            lines.append(f"    resolved in b: {key}")
    timing = diff.get("span_timing") or {}
    changed = sorted(timing.items(), key=lambda kv: abs(kv[1]["delta_ms"]), reverse=True)[:_TOP_SPANS]
    changed = [(k, v) for k, v in changed if v["delta_ms"]]
    if changed:
        lines.append("  span timing (mean, largest deltas):")
        for key, t in changed:
            lines.append(f"    {key}: {t['a_mean_ms']:.1f}ms -> {t['b_mean_ms']:.1f}ms ({t['delta_ms']:+.1f}ms)")
    return "\n".join(lines)


__all__ = ["diff_sessions", "format_diff"]
