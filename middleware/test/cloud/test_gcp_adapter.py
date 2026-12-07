"""GCP adapter against the fake transport and the certification kit (#841).

Not live-smoked. No test here contacts Google, and none is marked ``live_cloud``.
Cross runs the live smoke.
"""

from __future__ import annotations

import datetime as dt

import pytest
from middleware.src.cloud.adapter import AmbiguousSubmit, AttemptContext, OutOfStock, QuotaExceeded, SubmitRejected
from middleware.src.cloud.certification import certify
from middleware.src.cloud.cost.estimate import Estimate
from middleware.src.cloud.providers.gcp import (
    LIVE_SMOKED,
    LOCAL_PREFIX,
    QUOTA_URL,
    GcpAdapter,
    InMemoryGcpTransport,
    gcp_manifest,
    route,
)
from middleware.src.cloud.risk import Rule, RuleSet, load_seed
from middleware.src.cloud.risk.context import build_context
from middleware.src.cloud.settings import CloudSettings
from middleware.src.cloud.spec import ExecutionMode, JobSpec, Placement, Resources, ShardSpec, WorkloadKind

TODAY = dt.date(2026, 12, 5)


def _spec(runtime: float = 0.0, gpu: str | None = None, mode=ExecutionMode.MANAGED_BATCH, **params: object) -> JobSpec:
    body = {"expected_runtime_s": runtime, **params}
    resources = Resources(gpu_class=gpu, gpu_count=1 if gpu else 0)
    return JobSpec(
        WorkloadKind.EXTRACT,
        Placement("gcp", "us-central1", mode),
        (ShardSpec(0), ShardSpec(1)),
        resources=resources,
        params=body,
    )


def _adapter(transport: InMemoryGcpTransport | None = None) -> tuple[GcpAdapter, InMemoryGcpTransport]:
    transport = transport or InMemoryGcpTransport()
    return GcpAdapter(transport, project="it-test"), transport


def test_build_is_not_live_smoked() -> None:
    assert LIVE_SMOKED is False
    with pytest.raises(RuntimeError, match="not live-smoked"):
        GcpAdapter(InMemoryGcpTransport(), live=True)


def test_recorded_transport_passes_certification_without_leaving_the_process() -> None:
    adapter, transport = _adapter()
    report = certify(adapter, _spec, today=TODAY)
    assert report.ok, report.failed
    assert transport.docs == {}
    assert transport.calls
    assert all(str(call["path"]).startswith(LOCAL_PREFIX) for call in transport.calls)
    assert QUOTA_URL not in {call["path"] for call in transport.calls}
    spec = _spec()
    ctx = AttemptContext(spec.job_id, "a", 1, spec.idempotency_key(1), spec, (0, 1), "it-test", 0.0)
    fresh, _transport = _adapter()
    fresh.submit(ctx)
    collected = fresh.collect(ctx, 0)
    assert collected.verified
    assert collected.outputs == (f"gs://local-fake/{spec.job_id}/shard0",)


def test_cpu_stays_on_cloud_run_jobs_and_a_short_l4_job_may_use_the_service() -> None:
    cpu = route(_spec())
    assert cpu.surface == "cloud_run_job" and not cpu.refused
    short = route(_spec(runtime=600, gpu="L4", cloud_run_service=True))
    assert short.surface == "cloud_run_service"
    medium = route(_spec(runtime=2 * 3600, gpu="L4"))
    assert medium.surface == "cloud_run_job"
    assert any("service GPU greyed out" in note for note in medium.notes)


def test_long_gpu_jobs_move_to_gce_unless_the_timeout_is_overridden() -> None:
    long = route(_spec(runtime=13 * 3600, gpu="L4"))
    assert long.surface == "gce" and long.mode is ExecutionMode.INSTANCE
    assert any("greyed out" in note for note in long.notes)
    other = route(_spec(runtime=600, gpu="A100"))
    assert other.surface == "gce"
    overridden = route(_spec(runtime=13 * 3600, gpu="L4", allow_cloud_run_gpu_over_timeout=True))
    assert overridden.surface == "cloud_run_job" and overridden.override
    assert any(note.startswith("⚠") for note in overridden.notes)


def test_a_job_past_the_cpu_limit_is_rejected_before_any_create() -> None:
    adapter, transport = _adapter()
    spec = _spec(runtime=169 * 3600)
    ctx = AttemptContext(spec.job_id, "a", 1, spec.idempotency_key(1), spec, (0, 1), "it-test", 0.0)
    with pytest.raises(SubmitRejected, match="CPU limit"):
        adapter.submit(ctx)
    assert not any(call["method"] == "POST" for call in transport.calls)


def test_quota_and_stock_fail_closed_and_a_timeout_is_ambiguous() -> None:
    spec = _spec()

    def ctx() -> AttemptContext:
        return AttemptContext(spec.job_id, "a", 1, spec.idempotency_key(1), spec, (0, 1), "it-test", 0.0)

    quota_transport = InMemoryGcpTransport()
    quota_transport.fault = "quota"
    with pytest.raises(QuotaExceeded) as quota:
        GcpAdapter(quota_transport).submit(ctx())
    assert quota.value.request_url == QUOTA_URL
    assert quota_transport.docs == {}

    stock = InMemoryGcpTransport()
    stock.fault = "stock"
    with pytest.raises(OutOfStock):
        GcpAdapter(stock).submit(ctx())

    timed = InMemoryGcpTransport()
    timed.fault = "timeout_after_create"
    with pytest.raises(AmbiguousSubmit):
        GcpAdapter(timed).submit(ctx())
    assert len(timed.docs) == 1
    again = GcpAdapter(timed).submit(ctx())
    assert len(timed.docs) == 1
    assert again.resources[0].resource_id in timed.docs


def test_gpu_timeout_greys_out_in_the_risk_rules_and_an_edit_is_an_override() -> None:
    manifest = gcp_manifest()
    long_gpu = _spec(runtime=13 * 3600, gpu="L4")
    estimate = Estimate(False, runtime_s=13 * 3600)
    ctx = build_context(long_gpu, manifest, estimate, CloudSettings())
    diagnosis = RuleSet(load_seed()).evaluate(ctx)
    assert ctx["cap.max_task_s"] == 12 * 3600
    assert [item.rule_id for item in diagnosis.blocking] == ["cap.task_timeout"]

    long_cpu = _spec(runtime=13 * 3600)
    cpu_ctx = build_context(long_cpu, manifest, estimate, CloudSettings())
    assert cpu_ctx["cap.max_task_s"] == 168 * 3600
    assert not RuleSet(load_seed()).evaluate(cpu_ctx).blocking

    seed = load_seed()
    edited = next(rule for rule in seed if rule.id == "cap.task_timeout")
    disabled = Rule.from_dict({**edited.to_dict(), "enabled": False})
    overridden = RuleSet(seed, {disabled.id: disabled}).evaluate(ctx)
    assert not overridden.blocking and overridden.capability_override
