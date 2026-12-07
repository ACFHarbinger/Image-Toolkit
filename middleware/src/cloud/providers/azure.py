"""Azure adapter (#856). Not live-smoked.

In-memory transport only (``local://azure/``). No subscription secret, no
quota request, and no socket.

Routing, re-read against public docs on 2026-12-05:

* CPU uses Container Apps Jobs (managed batch)
* GPU uses virtual machines
* Azure Container Instances are not called. Serverless GPU exists for
  Container Apps in some regions, but this adapter does not query quota
  and does not send GPU work there
"""

from __future__ import annotations

from typing import Mapping, Optional, Protocol, Sequence

from ..adapter import (
    AmbiguousSubmit,
    AttemptContext,
    CapabilityManifest,
    CollectResult,
    Observation,
    OutOfStock,
    Plan,
    ProviderStatus,
    QuotaExceeded,
    ResourceRef,
    ShardStatus,
    SubmitReceipt,
    SubmitRejected,
)
from ..spec import ExecutionMode, JobSpec, StorageMethod

LIVE_SMOKED = False
VERIFIED_ON = "2026-12-05"
LOCAL_PREFIX = "local://azure/"
REGIONS = ("eastus", "westeurope", "westus3")

_STATUS = {
    "pending": ProviderStatus.PENDING,
    "running": ProviderStatus.RUNNING,
    "succeeded": ProviderStatus.SUCCEEDED,
    "failed": ProviderStatus.FAILED,
    "preempted": ProviderStatus.PREEMPTED,
}


class AzureTransport(Protocol):
    def exchange(
        self, method: str, path: str, body: Optional[Mapping[str, object]]
    ) -> tuple[int, Mapping[str, object]]:
        """One recorded call. Must not touch the network."""


def azure_manifest() -> CapabilityManifest:
    return CapabilityManifest(
        provider="azure",
        modes=frozenset({ExecutionMode.MANAGED_BATCH, ExecutionMode.INSTANCE}),
        storage=frozenset({StorageMethod.BUCKET}),
        gpu_classes=frozenset({"T4", "A100"}),
        regions=REGIONS,
        cpu_only_modes=frozenset({ExecutionMode.MANAGED_BATCH}),
        supports_spot=True,
        supports_labels=True,
        native_deadline=True,
        third_party_gpu_host=False,
        verified_on=VERIFIED_ON,
    )


def route(spec: JobSpec) -> tuple[ExecutionMode, str, tuple[str, ...]]:
    """CPU to Container Apps Jobs, GPU to a virtual machine. ACI is refused."""
    if spec.params.get("azure_aci"):
        return spec.placement.mode, "container_instances", ("ACI is not used; GPU jobs use a virtual machine",)
    if spec.resources.needs_gpu:
        notes: tuple[str, ...] = ()
        if spec.placement.mode is ExecutionMode.MANAGED_BATCH:
            notes = ("Container Apps Jobs stay CPU-only; this GPU job uses a virtual machine",)
        return ExecutionMode.INSTANCE, "virtual_machine", notes
    return ExecutionMode.MANAGED_BATCH, "container_apps_job", ()


class InMemoryAzureTransport:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []
        self.docs: dict[str, dict[str, object]] = {}
        self.fault: Optional[str] = None
        self._seq = 0

    def exchange(
        self, method: str, path: str, body: Optional[Mapping[str, object]]
    ) -> tuple[int, Mapping[str, object]]:
        if not str(path).startswith(LOCAL_PREFIX):
            raise RuntimeError(f"refusing non-local Azure call: {path}")
        payload = None if body is None else dict(body)
        self.calls.append({"method": method, "path": path, "body": payload})
        if method == "POST" and self.fault == "timeout":
            raise TimeoutError("no response")
        if method == "POST" and self.fault == "stock":
            return 409, {"message": "no capacity"}
        if method == "POST" and self.fault == "quota":
            return 429, {"message": "quota exceeded"}
        if method == "POST":
            return 200, self._create(payload or {})
        if method == "DELETE":
            self.docs.pop(_tail(path), None)
            return 200, {}
        if "/shards/" in path:
            return 200, {"outputs": [f"azure://local/{_query(path, 'job')}/shard{_tail(path)}"], "verified": True}
        if path.endswith("/resources"):
            return 200, {"resources": [dict(doc) for doc in self.docs.values()]}
        doc = self.docs.get(_tail(path))
        if doc is None:
            return 404, {}
        return 200, dict(doc)

    def _create(self, body: Mapping[str, object]) -> dict[str, object]:
        self._seq += 1
        doc: dict[str, object] = {
            "resource_id": f"az-r{self._seq}",
            "surface": body.get("surface", ""),
            "region": body.get("region", ""),
            "labels": dict(body.get("labels") or {}),
            "status": "running",
        }
        self.docs[str(doc["resource_id"])] = doc
        return dict(doc)


class AzureAdapter:
    name = "azure"

    def __init__(self, transport: AzureTransport, *, live: bool = False) -> None:
        if live:
            raise RuntimeError("AzureAdapter refuses live calls; this build is not live-smoked")
        self._transport = transport
        self._manifest = azure_manifest()

    def capabilities(self) -> CapabilityManifest:
        return self._manifest

    def plan(self, spec: JobSpec) -> Plan:
        mode, surface, notes = route(spec)
        kind = spec.resources.gpu_class or "cpu"
        return Plan(self.name, mode, spec.placement.region, kind, notes=notes)

    def submit(self, ctx: AttemptContext) -> SubmitReceipt:
        spec = ctx.spec
        spec.validate()
        if spec.placement.provider != self.name:
            raise SubmitRejected(f"placement provider is {spec.placement.provider!r}")
        mode, surface, notes = route(spec)
        if surface == "container_instances":
            raise SubmitRejected(notes[0])
        existing = [
            ref for ref in self.list_owned_resources(ctx.owner) if ref.tags.get("it-idem") == ctx.idempotency_key
        ]
        if existing:
            return SubmitReceipt(tuple(existing))
        body = {
            "surface": surface,
            "region": spec.placement.region,
            "labels": dict(ctx.tags),
            "image": spec.image,
            "gpu": spec.resources.gpu_class if spec.resources.needs_gpu else None,
            "priority": "spot" if spec.limits.spot_allowed and surface == "virtual_machine" else "regular",
        }
        path = f"{LOCAL_PREFIX}subscriptions/local/{surface}"
        try:
            status, created = self._transport.exchange("POST", path, body)
        except TimeoutError as exc:
            raise AmbiguousSubmit(str(exc)) from exc
        if status == 429:
            raise QuotaExceeded(str(created.get("message") or "quota exceeded"))
        if status in (409, 503):
            raise OutOfStock(str(created.get("message") or "no capacity"))
        if status >= 400:
            raise SubmitRejected(str(created.get("message") or f"HTTP {status}"))
        return SubmitReceipt((self._ref(created, spec.placement.region, surface),))

    def observe(self, ctx: AttemptContext, resources: Sequence[ResourceRef]) -> Observation:
        found: list[Mapping[str, object]] = []
        for ref in resources:
            status, body = self._transport.exchange("GET", f"{LOCAL_PREFIX}resources/{ref.resource_id}", None)
            if status == 200:
                found.append(body)
        if not found:
            return Observation(ProviderStatus.NOT_FOUND)
        provider_status = _STATUS.get(str(found[0].get("status", "running")), ProviderStatus.FAILED)
        shard_state = ShardStatus.SUCCEEDED if provider_status is ProviderStatus.SUCCEEDED else ShardStatus.RUNNING
        if provider_status in (ProviderStatus.FAILED, ProviderStatus.PREEMPTED):
            shard_state = ShardStatus.FAILED
        return Observation(provider_status, {index: shard_state for index in ctx.shard_indices})

    def collect(self, ctx: AttemptContext, shard_index: int) -> CollectResult:
        path = f"{LOCAL_PREFIX}shards/{shard_index}?job={ctx.job_id}"
        status, body = self._transport.exchange("GET", path, None)
        if status != 200:
            raise ConnectionError(f"shard {shard_index} outputs unavailable ({status})")
        outputs = tuple(str(item) for item in body.get("outputs", ()))
        return CollectResult(shard_index, outputs, bool(body.get("verified", False)))

    def teardown(self, resources: Sequence[ResourceRef]) -> bool:
        ok = True
        for ref in resources:
            status, _body = self._transport.exchange("DELETE", f"{LOCAL_PREFIX}resources/{ref.resource_id}", None)
            ok = ok and status in (200, 404)
        return ok

    def list_owned_resources(self, owner: str) -> list[ResourceRef]:
        status, body = self._transport.exchange("GET", f"{LOCAL_PREFIX}resources", None)
        if status != 200:
            return []
        found: list[ResourceRef] = []
        for doc in body.get("resources", ()):
            if not isinstance(doc, Mapping):
                continue
            labels = doc.get("labels") if isinstance(doc.get("labels"), Mapping) else {}
            if labels.get("it-owner") != owner:
                continue
            found.append(self._ref(doc, str(doc.get("region", "")), str(doc.get("surface", "job"))))
        return found

    def _ref(self, doc: Mapping[str, object], region: str, surface: str) -> ResourceRef:
        labels = doc.get("labels") if isinstance(doc.get("labels"), Mapping) else {}
        kind = "instance" if surface == "virtual_machine" or doc.get("surface") == "virtual_machine" else "job"
        return ResourceRef(self.name, kind, str(doc.get("resource_id", "")), region, dict(labels))


def _tail(path: str) -> str:
    return path.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]


def _query(path: str, name: str) -> str:
    query = path.split("?", 1)[1] if "?" in path else ""
    for part in query.split("&"):
        key, _, value = part.partition("=")
        if key == name:
            return value
    return ""
