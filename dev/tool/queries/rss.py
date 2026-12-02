"""RSS trajectory query (A5).

Scans a session's events for RSS-bearing caller fields (rss_mb / rss / rss_bytes)
and returns the (t, rss_mb) trajectory in time order. rss_across() and
investigation_rss() chain those trajectories over the sessions backing an
Investigation, to chart memory growth from run to run.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..model.session import Session


def rss_trajectory(session: Session) -> List[Tuple[float, float]]:
    """Return [(t, rss_mb)] for every event carrying an RSS field."""
    out: List[Tuple[float, float]] = []
    for e in session.events:
        value = None
        for key in ("rss_mb", "rss", "rss_bytes"):
            if key in e:
                value = e[key]
                break
        if value is None:
            continue
        try:
            mb = float(value)
        except (TypeError, ValueError):
            continue
        if key == "rss_bytes":
            mb /= 1024 * 1024
        out.append((float(e.get("t", 0)), mb))
    return out


def rss_peak(session: Session) -> float:
    traj = rss_trajectory(session)
    return max((mb for _, mb in traj), default=0.0)


def _wall_offset(session: Session) -> Optional[float]:
    """Unix time at t=0, from the first event carrying both t and wall."""
    for e in session.events:
        try:
            return float(e["wall"]) - float(e["t"])
        except (KeyError, TypeError, ValueError):
            continue
    return None


def rss_across(sessions: Iterable[Session]) -> Dict[str, Any]:
    """RSS over several sessions, ordered by wall clock.

    ``t`` restarts at 0 in every process, so sessions are ordered by the
    wall time of their first sample; sessions without ``wall`` keep their
    given order, after the rest.
    """
    rows: List[Dict[str, Any]] = []
    for session in sessions:
        traj = rss_trajectory(session)
        offset = _wall_offset(session)
        rows.append(
            {
                "session": str(session.path),
                "pid": session.pid,
                "wall_start": (offset + traj[0][0]) if (offset is not None and traj) else offset,
                "samples": len(traj),
                "first_mb": traj[0][1] if traj else None,
                "last_mb": traj[-1][1] if traj else None,
                "peak_mb": max(mb for _, mb in traj) if traj else None,
                "points": [
                    {"t": t, "wall": (offset + t) if offset is not None else None, "rss_mb": mb} for t, mb in traj
                ],
            }
        )
    rows.sort(key=lambda r: (r["wall_start"] is None, r["wall_start"] or 0.0))
    sampled = [r for r in rows if r["samples"]]
    peak = max(sampled, key=lambda r: r["peak_mb"], default=None)
    first = sampled[0]["first_mb"] if sampled else None
    last = sampled[-1]["last_mb"] if sampled else None
    return {
        "sessions": rows,
        "samples": sum(r["samples"] for r in rows),
        "peak_mb": peak["peak_mb"] if peak else None,
        "peak_session": peak["session"] if peak else None,
        "first_mb": first,
        "last_mb": last,
        "growth_mb": round(last - first, 3) if sampled else None,
    }


def investigation_rss(inv: Any) -> Dict[str, Any]:
    """rss_across() over an Investigation's linked sessions.

    Linked paths that no longer exist are listed under ``missing``.
    """
    sessions: List[Session] = []
    missing: List[str] = []
    for linked in inv.sessions:
        path = Path(linked)
        if not path.is_absolute():
            path = Path(inv.root) / path
        if path.is_file():
            sessions.append(Session.open(path))
        else:
            missing.append(str(path))
    report = rss_across(sessions)
    report["investigation"] = inv.name
    report["missing"] = missing
    return report


def _mb(value: Optional[float]) -> str:
    return "-" if value is None else f"{value:.1f} MB"


def format_rss_report(report: Dict[str, Any]) -> str:
    """Human-readable rendering of rss_across() / investigation_rss()."""
    title = f"RSS across {len(report['sessions'])} session(s)"
    if report.get("investigation"):
        title += f" of investigation {report['investigation']}"
    lines = [f"{title}, {report['samples']} sample(s)"]
    if report["samples"]:
        lines.append(f"  peak {_mb(report['peak_mb'])} in {Path(report['peak_session']).name}")
        lines.append(
            f"  first {_mb(report['first_mb'])} -> last {_mb(report['last_mb'])} (growth {report['growth_mb']:+.1f} MB)"
        )
    for row in report["sessions"]:
        when = (
            datetime.fromtimestamp(row["wall_start"], timezone.utc).isoformat(timespec="seconds")
            if row["wall_start"] is not None
            else "(no wall clock)"
        )
        if row["samples"]:
            lines.append(
                f"  {when}  pid {row['pid']}  samples={row['samples']}  "
                f"{_mb(row['first_mb'])} -> {_mb(row['last_mb'])}  peak {_mb(row['peak_mb'])}"
            )
        else:
            lines.append(f"  {when}  pid {row['pid']}  no RSS samples")
    for path in report.get("missing") or []:
        lines.append(f"  missing: {path}")
    return "\n".join(lines)


__all__ = ["format_rss_report", "investigation_rss", "rss_across", "rss_peak", "rss_trajectory"]
