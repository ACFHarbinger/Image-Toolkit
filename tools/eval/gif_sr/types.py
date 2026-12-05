"""Shared score records for the GIF SR harness."""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class MetricReading:
    """One metric on one case. ``available`` is false when the score was refused."""

    name: str
    value: float | None
    available: bool
    reason: str = ""

    def to_json(self) -> dict[str, object]:
        return asdict(self)


class MetricUnavailable(RuntimeError):
    """The metric is implemented but its weights or inputs are not usable."""
