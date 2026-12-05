"""Leak protection for cloud resources (#837).

Every resource is supposed to carry ``it-job-id``, ``it-owner`` and
``it-expires-at``. The orphan report only classifies what an adapter still
lists. It does not tear anything down: a sweep that deletes on its own is
the leak this module is here to keep visible.

The in-instance dead-man is the same deadline the tag stores (whole seconds,
matching :class:`AttemptContext`). A worker calls :func:`deadman_should_stop`
on its own clock and exits when it returns a reason. No provider SDK is
involved. Adapters that advertise ``native_deadline`` still get that tag and
still arm the dead-man; the provider timer is a second copy, not a replacement.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

from .adapter import TAG_EXPIRES, TAG_JOB, TAG_OWNER, ResourceRef

REQUIRED_TAGS = (TAG_JOB, TAG_OWNER, TAG_EXPIRES)

_MISSING = "missing-tags"
_FOREIGN = "foreign-owner"
_UNKNOWN = "unknown-job"
_EXPIRED = "expired"


@dataclass(frozen=True)
class Orphan:
    resource: ResourceRef
    reason: str


@dataclass(frozen=True)
class SweepReport:
    """``orphans`` are shown to the operator. ``kept`` are still in their window."""

    orphans: tuple[Orphan, ...]
    kept: tuple[ResourceRef, ...]


@dataclass(frozen=True)
class DeadlinePlan:
    """``expires_at`` is the whole-second tag value, not the raw float."""

    expires_at: int
    native: bool
    mechanism: str


def deadline_seconds(expires_at: float) -> int:
    """The value stored in ``it-expires-at`` (truncates toward zero)."""
    return int(expires_at)


def tag_gaps(tags: Mapping[str, str]) -> tuple[str, ...]:
    """Required tags that are blank or, for the expiry tag, not a number."""
    missing: list[str] = []
    for key in REQUIRED_TAGS:
        if not str(tags.get(key, "")).strip():
            missing.append(key)
    if TAG_EXPIRES not in missing:
        try:
            float(tags[TAG_EXPIRES])
        except (TypeError, ValueError):
            missing.append(TAG_EXPIRES)
    return tuple(missing)


def orphan_report(
    resources: Sequence[ResourceRef],
    known_job_ids: frozenset[str],
    now: float,
    owner: str,
) -> SweepReport:
    """Classify owned resources. One reason each, in input order. No deletions."""
    orphans: list[Orphan] = []
    kept: list[ResourceRef] = []
    for resource in resources:
        reason = _reason(resource, known_job_ids, now, owner)
        if reason is None:
            kept.append(resource)
        else:
            orphans.append(Orphan(resource, reason))
    return SweepReport(tuple(orphans), tuple(kept))


def _reason(
    resource: ResourceRef,
    known_job_ids: frozenset[str],
    now: float,
    owner: str,
) -> str | None:
    if tag_gaps(resource.tags):
        return _MISSING
    if resource.tags.get(TAG_OWNER) != owner:
        return _FOREIGN
    if resource.tags.get(TAG_JOB, "") not in known_job_ids:
        return _UNKNOWN
    if float(resource.tags[TAG_EXPIRES]) <= now:
        return _EXPIRED
    return None


def deadman_should_stop(
    now: float,
    expires_at: float,
    last_heartbeat: float | None,
    heartbeat_grace_s: float,
) -> str | None:
    """Why an instance must exit, or ``None`` while it may keep running.

    ``expired`` wins once ``now`` reaches the deadline. ``heartbeat-lost``
    fires when the desktop has not checked in within the grace, including
    when no heartbeat has ever arrived. The caller exits the process; this
    function does not contact a provider.
    """
    if heartbeat_grace_s < 0:
        raise ValueError("heartbeat grace must be non-negative")
    if now >= expires_at:
        return _EXPIRED
    if last_heartbeat is None or now - last_heartbeat > heartbeat_grace_s:
        return "heartbeat-lost"
    return None


def deadline_plan(native_deadline: bool, expires_at: float) -> DeadlinePlan:
    """Native provider timers are additive. The dead-man stays armed either way."""
    deadline = deadline_seconds(expires_at)
    if native_deadline:
        return DeadlinePlan(deadline, True, "provider-deadline+deadman")
    return DeadlinePlan(deadline, False, "deadman")


def protection_record(
    native_deadline: bool,
    expires_at: float,
    resources: Sequence[ResourceRef],
) -> dict[str, object]:
    """Event payload recorded after a submit that returned resource ids."""
    plan = deadline_plan(native_deadline, expires_at)
    untagged = []
    for resource in resources:
        missing = tag_gaps(resource.tags)
        if missing:
            untagged.append({"resource_id": resource.resource_id, "missing": list(missing)})
    return {
        "expires_at": plan.expires_at,
        "mechanism": plan.mechanism,
        "untagged": untagged,
    }


__all__ = [
    "REQUIRED_TAGS",
    "DeadlinePlan",
    "Orphan",
    "SweepReport",
    "deadline_plan",
    "deadline_seconds",
    "deadman_should_stop",
    "orphan_report",
    "protection_record",
    "tag_gaps",
]
