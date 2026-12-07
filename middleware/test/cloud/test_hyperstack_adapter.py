"""Hyperstack adapter against the in-memory transport (#859). Not live-smoked."""

from __future__ import annotations

import datetime as dt

import pytest
from middleware.src.cloud.adapter import AttemptContext, OutOfStock
from middleware.src.cloud.certification import certify
from middleware.src.cloud.providers.hyperstack import (
    LIVE_SMOKED,
    LOCAL_PREFIX,
    HyperstackAdapter,
    InMemoryHyperstackTransport,
    flavor_name,
)
from middleware.src.cloud.spec import ExecutionMode, JobSpec, Limits, Placement, Resources, ShardSpec, WorkloadKind

TODAY = dt.date(2026, 12, 5)


def _spec(
    limits: Limits | None = None,
    resources: Resources | None = None,
    mode: ExecutionMode = ExecutionMode.INSTANCE,
) -> JobSpec:
    return JobSpec(
        WorkloadKind.EXTRACT,
        Placement("hyperstack", "CANADA-1", mode),
        (ShardSpec(0),),
        resources=resources or Resources(),
        limits=limits or Limits(),
    )


def test_not_live_smoked() -> None:
    assert LIVE_SMOKED is False
    with pytest.raises(RuntimeError, match="not live-smoked"):
        HyperstackAdapter(InMemoryHyperstackTransport(), live=True)


def test_certification_and_label_put_keep_the_floating_ip_off() -> None:
    transport = InMemoryHyperstackTransport()
    adapter = HyperstackAdapter(transport)
    report = certify(adapter, _spec, today=TODAY)
    assert report.ok, report.failed
    posts = [call for call in transport.calls if call["method"] == "POST"]
    puts = [call for call in transport.calls if call["method"] == "PUT"]
    assert len(posts) == 1 and posts[0]["body"]["assign_floating_ip"] is False
    assert "labels" not in posts[0]["body"]
    assert puts and puts[0]["path"].endswith("/label")
    assert puts[0]["body"]["labels"]["it-owner"] == "it-certify"
    assert all(str(call["path"]).startswith(LOCAL_PREFIX) for call in transport.calls)
    assert transport.docs == {}


def test_spot_is_a_flavour_name_and_stockout_does_not_create() -> None:
    spec = _spec(limits=Limits(spot_allowed=True), resources=Resources(gpu_class="H100", gpu_count=1))
    assert flavor_name(spec) == "H100-spot"
    transport = InMemoryHyperstackTransport()
    transport.fault = "stock"
    adapter = HyperstackAdapter(transport)
    ctx = AttemptContext(spec.job_id, "a", 1, spec.idempotency_key(1), spec, (0,), "it-test", 0.0)
    with pytest.raises(OutOfStock):
        adapter.submit(ctx)
    assert not any(call["method"] == "POST" for call in transport.calls)


def test_managed_batch_is_submitted_as_the_planned_instance() -> None:
    transport = InMemoryHyperstackTransport()
    adapter = HyperstackAdapter(transport)
    spec = _spec(mode=ExecutionMode.MANAGED_BATCH)
    planned = adapter.plan(spec)
    assert planned.mode is ExecutionMode.INSTANCE
    assert any("instance-only" in note for note in planned.notes)
    ctx = AttemptContext(spec.job_id, "a", 1, spec.idempotency_key(1), spec, (0,), "it-test", 0.0)
    first = adapter.submit(ctx)
    second = adapter.submit(ctx)
    assert first.resources[0].resource_id == second.resources[0].resource_id
    posts = [call for call in transport.calls if call["method"] == "POST"]
    assert len(posts) == 1 and posts[0]["body"]["assign_floating_ip"] is False
