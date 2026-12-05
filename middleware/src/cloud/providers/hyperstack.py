"""Hyperstack adapter (#859). Not live-smoked.

In-memory transport only (``local://hyperstack/``). No API key, no socket,
no floating IP, and no call to the stock endpoint on the public internet.

Re-read from public docs on 2026-12-05 (docs.hyperstack.cloud and the
Infrahub API reference):

* instances only; stock is ``GET /core/stocks``; spot is a separate model
  name, not a boolean
* labels are applied with ``PUT /core/virtual-machines/{id}/label``
* ``assign_floating_ip`` stays false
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
LOCAL_PREFIX = "local://hyperstack/"
REGIONS = ("CANADA-1", "NORWAY-1", "US-1")

_STATUS = {
    "pending": ProviderStatus.PENDING,
    "running": ProviderStatus.RUNNING,
    "succeeded": ProviderStatus.SUCCEEDED,
    "failed": ProviderStatus.FAILED,
    "preempted": ProviderStatus.PREEMPTED,
}


class HyperstackTransport(Protocol):
    def exchange(
        self, method: str, path: str, body: Optional[Mapping[str, object]]
    ) -> tuple[int, Mapping[str, object]]:
        """One recorded call. Must not touch the network."""


def hyperstack_manifest() -> CapabilityManifest:
    return CapabilityManifest(
        provider="hyperstack",
        modes=frozenset({ExecutionMode.INSTANCE}),
        storage=frozenset({StorageMethod.BUCKET}),
        gpu_classes=frozenset({"H100", "A100", "L40"}),
        regions=REGIONS,
        supports_spot=True,
        supports_labels=True,
        native_deadline=False,
        third_party_gpu_host=True,
        verified_on=VERIFIED_ON,
    )


def flavor_name(spec: JobSpec) -> str:
    """Spot is a different flavour name, never a boolean on the create body."""
    base = spec.placement.instance_type or spec.resources.gpu_class or "n1-cpu-small"
    if spec.limits.spot_allowed and "spot" not in base.lower():
        return f"{base}-spot"
    return base


class InMemoryHyperstackTransport:
    def __init__(self, statuses: Sequence[str] = ("running",)) -> None:
        self.statuses = list(statuses)
        self.calls: list[dict[str, object]] = []
        self.docs: dict[str, dict[str, object]] = {}
        self.fault: Optional[str] = None
        self._seq = 0

    def exchange(
        self, method: str, path: str, body: Optional[Mapping[str, object]]
    ) -> tuple[int, Mapping[str, object]]:
        if not str(path).startswith(LOCAL_PREFIX):
            raise RuntimeError(f"refusing non-local Hyperstack call: {path}")
        payload = None if body is None else dict(body)
        self.calls.append({"method": method, "path": path, "body": payload})
        if method == "POST" and self.fault == "timeout":
            raise TimeoutError("no response")
        if method == "GET" and path.startswith(f"{LOCAL_PREFIX}core/stocks"):
            available = "0" if self.fault == "stock" else "10+"
            return 200, {"available": available}
        if method == "POST" and self.fault == "quota":
            return 429, {"message": "quota exceeded"}
        if method == "POST":
            return 200, self._create(payload or {})
        if method == "PUT" and path.endswith("/label"):
            vm_id = path.split("/core/virtual-machines/", 1)[1].split("/", 1)[0]
            doc = self.docs.get(vm_id)
            if doc is None:
                return 404, {}
            doc["labels"] = dict(payload.get("labels") or {}) if payload else {}
            return 200, dict(doc)
        if method == "DELETE":
            self.docs.pop(_tail(path), None)
            return 200, {}
        if "/shards/" in path:
            return 200, {"outputs": [f"hs://local/{_query(path, 'job')}/shard{_tail(path)}"], "verified": True}
        if path.endswith("/virtual-machines"):
            return 200, {"resources": [dict(doc) for doc in self.docs.values()]}
        doc = self.docs.get(_tail(path))
        if doc is None:
            return 404, {}
        viewed = dict(doc)
        viewed["status"] = self.statuses[0] if self.statuses else "running"
        return 200, viewed

    def _create(self, body: Mapping[str, object]) -> dict[str, object]:
        self._seq += 1
        doc: dict[str, object] = {
            "resource_id": f"hs-r{self._seq}",
            "region": body.get("region", ""),
            "flavor_name": body.get("flavor_name", ""),
            "assign_floating_ip": body.get("assign_floating_ip"),
            "labels": {},
            "status": "running",
        }
        self.docs[str(doc["resource_id"])] = doc
        return dict(doc)


class HyperstackAdapter:
    name = "hyperstack"

    def __init__(self, transport: HyperstackTransport, *, live: bool = False) -> None:
        if live:
            raise RuntimeError("HyperstackAdapter refuses live calls; this build is not live-smoked")
        self._transport = transport
        self._manifest = hyperstack_manifest()

    def capabilities(self) -> CapabilityManifest:
        return self._manifest

    def plan(self, spec: JobSpec) -> Plan:
        notes: list[str] = []
        if spec.placement.mode is not ExecutionMode.INSTANCE:
            notes.append("Hyperstack is instance-only; managed batch is greyed out")
        if spec.limits.spot_allowed:
            notes.append(f"spot uses flavour {flavor_name(spec)}")
        return Plan(self.name, ExecutionMode.INSTANCE, spec.placement.region, flavor_name(spec), notes=tuple(notes))

    def submit(self, ctx: AttemptContext) -> SubmitReceipt:
        spec = ctx.spec
        spec.validate()
        if spec.placement.provider != self.name:
            raise SubmitRejected(f"placement provider is {spec.placement.provider!r}")
        if spec.placement.mode is not ExecutionMode.INSTANCE:
            raise SubmitRejected("Hyperstack is instance-only")
        existing = [
            ref for ref in self.list_owned_resources(ctx.owner) if ref.tags.get("it-idem") == ctx.idempotency_key
        ]
        if existing:
            return SubmitReceipt(tuple(existing))
        flavor = flavor_name(spec)
        stock_path = f"{LOCAL_PREFIX}core/stocks?flavor={flavor}&region={spec.placement.region}"
        stock_status, stock = self._transport.exchange("GET", stock_path, None)
        if stock_status != 200 or str(stock.get("available", "0")) in ("0", ""):
            raise OutOfStock(f"no stock for {flavor} in {spec.placement.region}")
        body = {
            "region": spec.placement.region,
            "flavor_name": flavor,
            "assign_floating_ip": False,
            "count": 1,
            "image_name": spec.image,
        }
        try:
            status, created = self._transport.exchange("POST", f"{LOCAL_PREFIX}core/virtual-machines", body)
        except TimeoutError as exc:
            raise AmbiguousSubmit(str(exc)) from exc
        if status == 429:
            raise QuotaExceeded(str(created.get("message") or "quota exceeded"))
        if status >= 400:
            raise SubmitRejected(str(created.get("message") or f"HTTP {status}"))
        vm_id = str(created.get("resource_id", ""))
        labeled = self._transport.exchange(
            "PUT", f"{LOCAL_PREFIX}core/virtual-machines/{vm_id}/label", {"labels": dict(ctx.tags)}
        )
        if labeled[0] >= 400:
            raise AmbiguousSubmit(f"instance {vm_id} exists but labels were not applied")
        return SubmitReceipt((self._ref(labeled[1], spec.placement.region),))

    def observe(self, ctx: AttemptContext, resources: Sequence[ResourceRef]) -> Observation:
        found: list[Mapping[str, object]] = []
        for ref in resources:
            status, body = self._transport.exchange(
                "GET", f"{LOCAL_PREFIX}core/virtual-machines/{ref.resource_id}", None
            )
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
            status, _body = self._transport.exchange(
                "DELETE", f"{LOCAL_PREFIX}core/virtual-machines/{ref.resource_id}", None
            )
            ok = ok and status in (200, 404)
        return ok

    def list_owned_resources(self, owner: str) -> list[ResourceRef]:
        status, body = self._transport.exchange("GET", f"{LOCAL_PREFIX}core/virtual-machines", None)
        if status != 200:
            return []
        found: list[ResourceRef] = []
        for doc in body.get("resources", ()):
            if not isinstance(doc, Mapping):
                continue
            labels = doc.get("labels") if isinstance(doc.get("labels"), Mapping) else {}
            if labels.get("it-owner") != owner:
                continue
            found.append(self._ref(doc, str(doc.get("region", ""))))
        return found

    def _ref(self, doc: Mapping[str, object], region: str) -> ResourceRef:
        labels = doc.get("labels") if isinstance(doc.get("labels"), Mapping) else {}
        return ResourceRef(self.name, "instance", str(doc.get("resource_id", "")), region, dict(labels))


def _tail(path: str) -> str:
    return path.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]


def _query(path: str, name: str) -> str:
    query = path.split("?", 1)[1] if "?" in path else ""
    for part in query.split("&"):
        key, _, value = part.partition("=")
        if key == name:
            return value
    return ""
