"""Azure adapter against the in-memory transport (#856). Not live-smoked."""

from __future__ import annotations

import datetime as dt

import pytest
from middleware.src.cloud.adapter import AttemptContext, SubmitRejected
from middleware.src.cloud.certification import certify
from middleware.src.cloud.cost.estimate import Estimate
from middleware.src.cloud.providers.azure import (
    LIVE_SMOKED,
    LOCAL_PREFIX,
    AzureAdapter,
    InMemoryAzureTransport,
    azure_manifest,
    route,
)
from middleware.src.cloud.risk import RuleSet, load_seed
from middleware.src.cloud.risk.context import build_context
from middleware.src.cloud.settings import CloudSettings
from middleware.src.cloud.spec import ExecutionMode, JobSpec, Placement, Resources, ShardSpec, WorkloadKind

TODAY = dt.date(2026, 12, 5)


def _spec(gpu: str | None = None, mode: ExecutionMode = ExecutionMode.MANAGED_BATCH, **params: object) -> JobSpec:
    return JobSpec(
        WorkloadKind.EXTRACT,
        Placement("azure", "eastus", mode),
        (ShardSpec(0),),
        resources=Resources(gpu_class=gpu, gpu_count=1 if gpu else 0),
        params=params,
    )


def _ctx(spec: JobSpec) -> AttemptContext:
    return AttemptContext(spec.job_id, "a", 1, spec.idempotency_key(1), spec, (0,), "it-test", 0.0)


def test_not_live_smoked() -> None:
    assert LIVE_SMOKED is False
    with pytest.raises(RuntimeError, match="not live-smoked"):
        AzureAdapter(InMemoryAzureTransport(), live=True)


def test_certification_uses_only_the_local_transport() -> None:
    transport = InMemoryAzureTransport()
    report = certify(AzureAdapter(transport), _spec, today=TODAY)
    assert report.ok, report.failed
    posts = [call for call in transport.calls if call["method"] == "POST"]
    assert len(posts) == 1 and posts[0]["body"]["surface"] == "container_apps_job"
    assert all(str(call["path"]).startswith(LOCAL_PREFIX) for call in transport.calls)
    assert transport.docs == {}


def test_gpu_uses_a_virtual_machine_and_aci_is_refused() -> None:
    spec = _spec(gpu="T4", mode=ExecutionMode.MANAGED_BATCH)
    mode, surface, notes = route(spec)
    assert mode is ExecutionMode.INSTANCE and surface == "virtual_machine"
    assert notes
    transport = InMemoryAzureTransport()
    AzureAdapter(transport).submit(_ctx(spec))
    post = next(call for call in transport.calls if call["method"] == "POST")
    assert post["body"]["surface"] == "virtual_machine"
    assert "virtual_machine" in str(post["path"])

    aci = _spec(gpu="T4", azure_aci=True)
    refused = InMemoryAzureTransport()
    with pytest.raises(SubmitRejected, match="ACI is not used"):
        AzureAdapter(refused).submit(_ctx(aci))
    assert not any(call["method"] == "POST" for call in refused.calls)


def test_container_apps_jobs_are_greyed_out_for_gpu() -> None:
    spec = _spec(gpu="A100")
    ctx = build_context(spec, azure_manifest(), Estimate(False, runtime_s=600), CloudSettings())
    diagnosis = RuleSet(load_seed()).evaluate(ctx)
    assert ctx["cap.mode_cpu_only"] is True
    assert "cap.gpu_on_cpu_only_mode" in [item.rule_id for item in diagnosis.blocking]
