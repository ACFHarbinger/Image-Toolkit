"""Same job specs through the GCP, Hyperstack, and Azure local adapters.

Not live-smoked. Routing may differ by provider. Faults, idempotency, and
"submit does what plan() said" must agree.
"""

from __future__ import annotations

import datetime as dt

import pytest
from middleware.src.cloud.adapter import AmbiguousSubmit, AttemptContext, OutOfStock, QuotaExceeded, SubmitRejected
from middleware.src.cloud.certification import certify
from middleware.src.cloud.providers.azure import AzureAdapter, InMemoryAzureTransport
from middleware.src.cloud.providers.azure import route as azure_route
from middleware.src.cloud.providers.gcp import GcpAdapter, InMemoryGcpTransport
from middleware.src.cloud.providers.gcp import route as gcp_route
from middleware.src.cloud.providers.hyperstack import HyperstackAdapter, InMemoryHyperstackTransport
from middleware.src.cloud.spec import ExecutionMode, JobSpec, Limits, Placement, Resources, ShardSpec, WorkloadKind

TODAY = dt.date(2026, 12, 5)
REGIONS = {"gcp": "us-central1", "azure": "eastus", "hyperstack": "CANADA-1"}
CPU_SURFACE = {"gcp": "cloud_run_job", "azure": "container_apps_job", "hyperstack": "instance"}
SHORT_GPU_SURFACE = {"gcp": "cloud_run_job", "azure": "virtual_machine", "hyperstack": "instance"}
LONG_GPU_SURFACE = {"gcp": "gce", "azure": "virtual_machine", "hyperstack": "instance"}


def _pair(name: str):
    if name == "gcp":
        transport = InMemoryGcpTransport()
        return GcpAdapter(transport, project="it-test"), transport
    if name == "azure":
        transport = InMemoryAzureTransport()
        return AzureAdapter(transport), transport
    transport = InMemoryHyperstackTransport()
    return HyperstackAdapter(transport), transport


def _spec(
    provider: str,
    *,
    gpu: str | None = None,
    runtime: float = 60,
    mode: ExecutionMode = ExecutionMode.MANAGED_BATCH,
) -> JobSpec:
    return JobSpec(
        WorkloadKind.EXTRACT,
        Placement(provider, REGIONS[provider], mode),
        (ShardSpec(0), ShardSpec(1)),
        resources=Resources(gpu_class=gpu, gpu_count=1 if gpu else 0),
        limits=Limits(),
        params={"expected_runtime_s": runtime},
    )


def _ctx(spec: JobSpec) -> AttemptContext:
    return AttemptContext(spec.job_id, "a", 1, spec.idempotency_key(1), spec, (0, 1), "it-planner", 0.0)


def _surface(provider: str, transport) -> str:
    post = next(call for call in transport.calls if call["method"] == "POST")
    body = post["body"]
    if provider == "hyperstack":
        assert body["assign_floating_ip"] is False
        assert "spot" not in body
        return "instance"
    return str(body["surface"])


def _posts(transport) -> int:
    return sum(1 for call in transport.calls if call["method"] == "POST")


@pytest.mark.parametrize("provider", ["gcp", "azure", "hyperstack"])
def test_local_only_and_certification_agrees(provider: str) -> None:
    adapter, transport = _pair(provider)
    mode = ExecutionMode.INSTANCE if provider == "hyperstack" else ExecutionMode.MANAGED_BATCH
    report = certify(adapter, lambda: _spec(provider, mode=mode), today=TODAY)
    assert report.ok, report.failed
    assert transport.docs == {}
    assert all(str(call["path"]).startswith("local://") for call in transport.calls)


@pytest.mark.parametrize("provider", ["gcp", "azure", "hyperstack"])
@pytest.mark.parametrize(
    ("gpu", "runtime", "expected"),
    [
        (None, 60, CPU_SURFACE),
        ("L4", 600, SHORT_GPU_SURFACE),
        ("L4", 13 * 3600, LONG_GPU_SURFACE),
    ],
)
def test_same_spec_routes_and_resubmit_keeps_one_resource(provider, gpu, runtime, expected) -> None:
    adapter, transport = _pair(provider)
    spec = _spec(provider, gpu=gpu, runtime=runtime)
    planned = adapter.plan(spec)
    assert planned == adapter.plan(spec)
    assert planned.mode in adapter.capabilities().modes
    ctx = _ctx(spec)
    first = adapter.submit(ctx)
    second = adapter.submit(ctx)
    assert first.resources[0].resource_id == second.resources[0].resource_id
    assert _posts(transport) == 1
    assert _surface(provider, transport) == expected[provider]
    assert first.resources[0].tags.get("it-job-id") == spec.job_id
    assert first.resources[0].tags.get("it-owner") == "it-planner"
    if provider == "gcp" and gpu == "L4" and runtime > 12 * 3600:
        assert planned.mode is ExecutionMode.INSTANCE
        assert any("greyed out" in note for note in planned.notes)
    if provider == "azure" and gpu:
        assert azure_route(spec)[0] is ExecutionMode.INSTANCE
    if provider == "gcp" and gpu == "L4" and runtime == 600:
        assert gcp_route(spec).surface == "cloud_run_job"


@pytest.mark.parametrize("provider", ["gcp", "azure", "hyperstack"])
@pytest.mark.parametrize(
    ("fault", "error"),
    [("quota", QuotaExceeded), ("stock", OutOfStock), ("timeout", AmbiguousSubmit)],
)
def test_faults_agree_and_leave_nothing_billable(provider: str, fault: str, error: type[Exception]) -> None:
    adapter, transport = _pair(provider)
    transport.fault = fault
    mode = ExecutionMode.INSTANCE if provider == "hyperstack" else ExecutionMode.MANAGED_BATCH
    with pytest.raises(error):
        adapter.submit(_ctx(_spec(provider, mode=mode)))
    assert transport.docs == {}


def test_refused_placements_do_not_create_a_resource() -> None:
    gcp, gcp_transport = _pair("gcp")
    with pytest.raises(SubmitRejected):
        gcp.submit(_ctx(_spec("gcp", runtime=169 * 3600)))
    assert gcp_transport.docs == {}

    azure, azure_transport = _pair("azure")
    base = _spec("azure", gpu="T4")
    aci = JobSpec(
        base.kind,
        base.placement,
        base.shards,
        resources=base.resources,
        params={**base.params, "azure_aci": True},
    )
    with pytest.raises(SubmitRejected, match="ACI"):
        azure.submit(_ctx(aci))
    assert azure_transport.docs == {}
