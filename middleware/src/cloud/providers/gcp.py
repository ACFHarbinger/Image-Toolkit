"""GCP adapter (#841). Not live-smoked.

Speaks the provider contract through an injected transport. The only
transport in this tree is in-memory and accepts ``local://gcp/`` paths, so
nothing here opens a socket, reads credentials, or creates a cloud resource.

Timeouts re-read from public Cloud Run docs on 2026-12-05:

* services, CPU and GPU: 60 minutes
  (https://docs.cloud.google.com/run/quotas)
* jobs without a GPU: 168 hours; jobs with a GPU: 12 hours, preview
  (https://docs.cloud.google.com/run/docs/configuring/task-timeout)

A GPU estimate over the job limit is planned onto GCE. Cloud Run stays
available for that job only when ``params['allow_cloud_run_gpu_over_timeout']``
is set, and a later provider failure is then structural.
"""

from __future__ import annotations

from dataclasses import dataclass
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
from ..cost.estimate import expected_runtime_s
from ..spec import ExecutionMode, JobSpec, StorageMethod

LIVE_SMOKED = False
VERIFIED_ON = "2026-12-05"
CLOUD_RUN_SERVICE_TIMEOUT_S = 3600
CLOUD_RUN_JOB_CPU_TIMEOUT_S = 168 * 3600
CLOUD_RUN_JOB_GPU_TIMEOUT_S = 12 * 3600
CLOUD_RUN_GPU_CLASS = "L4"
QUOTA_URL = "https://console.cloud.google.com/iam-admin/quotas"
LOCAL_PREFIX = "local://gcp/"

# Roles a later live deploy would grant. Nothing in this module binds them.
IAM_ROLES = (
    "roles/run.developer",
    "roles/compute.instanceAdmin.v1",
    "roles/storage.objectAdmin",
    "roles/iam.serviceAccountUser",
)

_STATUS = {
    "pending": ProviderStatus.PENDING,
    "provisioning": ProviderStatus.PROVISIONING,
    "running": ProviderStatus.RUNNING,
    "succeeded": ProviderStatus.SUCCEEDED,
    "failed": ProviderStatus.FAILED,
    "preempted": ProviderStatus.PREEMPTED,
}


class GcpTransport(Protocol):
    def exchange(
        self, method: str, path: str, body: Optional[Mapping[str, object]]
    ) -> tuple[int, Mapping[str, object]]:
        """One recorded call. Implementations must not touch the network."""


def gcp_manifest() -> CapabilityManifest:
    return CapabilityManifest(
        provider="gcp",
        modes=frozenset({ExecutionMode.MANAGED_BATCH, ExecutionMode.INSTANCE}),
        storage=frozenset({StorageMethod.BUCKET}),
        gpu_classes=frozenset({CLOUD_RUN_GPU_CLASS, "T4", "A100", "H100"}),
        regions=("us-central1", "us-east1", "us-west1", "europe-west1", "europe-west4", "asia-east1"),
        max_task_seconds={
            ExecutionMode.MANAGED_BATCH.value: CLOUD_RUN_JOB_CPU_TIMEOUT_S,
            f"{ExecutionMode.MANAGED_BATCH.value}:gpu": CLOUD_RUN_JOB_GPU_TIMEOUT_S,
            "cloud_run_service": CLOUD_RUN_SERVICE_TIMEOUT_S,
            "cloud_run_service:gpu": CLOUD_RUN_SERVICE_TIMEOUT_S,
        },
        supports_spot=True,
        supports_labels=True,
        native_deadline=True,
        third_party_gpu_host=False,
        verified_on=VERIFIED_ON,
    )


@dataclass(frozen=True)
class _Route:
    mode: ExecutionMode
    surface: str
    notes: tuple[str, ...]
    refused: bool = False
    override: bool = False


def route(spec: JobSpec) -> _Route:
    """Pick Cloud Run, Cloud Run Jobs, or GCE. Pure: no transport, no clock."""
    runtime = expected_runtime_s(spec)
    if not spec.resources.needs_gpu:
        return _cpu_route(spec, runtime)
    return _gpu_route(spec, runtime)


def _cpu_route(spec: JobSpec, runtime: float) -> _Route:
    if runtime > CLOUD_RUN_JOB_CPU_TIMEOUT_S:
        return _Route(
            ExecutionMode.MANAGED_BATCH,
            "cloud_run_job",
            (f"estimate {runtime:.0f}s exceeds the Cloud Run Jobs CPU limit",),
            refused=True,
        )
    if spec.params.get("cloud_run_service") and runtime <= CLOUD_RUN_SERVICE_TIMEOUT_S:
        return _Route(ExecutionMode.MANAGED_BATCH, "cloud_run_service", ())
    return _Route(ExecutionMode.MANAGED_BATCH, "cloud_run_job", ())


def _gpu_route(spec: JobSpec, runtime: float) -> _Route:
    notes: list[str] = []
    l4 = (spec.resources.gpu_class or CLOUD_RUN_GPU_CLASS) == CLOUD_RUN_GPU_CLASS
    if not l4:
        notes.append(f"Cloud Run GPU is {CLOUD_RUN_GPU_CLASS}-only; {spec.resources.gpu_class} uses GCE")
    override = bool(spec.params.get("allow_cloud_run_gpu_over_timeout"))
    wants_service = bool(spec.params.get("cloud_run_service"))
    on_batch = spec.placement.mode is ExecutionMode.MANAGED_BATCH
    fits_job = runtime <= CLOUD_RUN_JOB_GPU_TIMEOUT_S
    if l4 and on_batch and fits_job:
        if wants_service and runtime <= CLOUD_RUN_SERVICE_TIMEOUT_S:
            return _Route(ExecutionMode.MANAGED_BATCH, "cloud_run_service", tuple(notes))
        if runtime > CLOUD_RUN_SERVICE_TIMEOUT_S:
            notes.append("Cloud Run service GPU greyed out: estimate exceeds 3600s")
        return _Route(ExecutionMode.MANAGED_BATCH, "cloud_run_job", tuple(notes))
    if l4 and on_batch and override and not fits_job:
        notes.append("⚠ Cloud Run GPU timeout overridden; a provider failure is structural")
        return _Route(ExecutionMode.MANAGED_BATCH, "cloud_run_job", tuple(notes), override=True)
    if l4 and not fits_job:
        notes.append("Cloud Run GPU greyed out: estimate exceeds the verified 12h job limit")
    return _Route(ExecutionMode.INSTANCE, "gce", tuple(notes))


class InMemoryGcpTransport:
    """Records the REST calls the adapter would make. No sockets."""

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
            raise RuntimeError(f"refusing non-local GCP call: {path}")
        payload = None if body is None else dict(body)
        self.calls.append({"method": method, "path": path, "body": payload})
        if method == "POST" and self.fault == "timeout":
            raise TimeoutError("no response")
        if method == "POST" and self.fault == "timeout_after_create":
            created = self._create(payload or {})
            self.fault = None
            raise TimeoutError(f"timed out after creating {created['resource_id']}")
        if method == "POST" and self.fault == "quota":
            return 429, {"message": "quota exceeded", "quota_url": QUOTA_URL}
        if method == "POST" and self.fault == "stock":
            return 409, {"message": "no capacity"}
        if method == "POST":
            return 200, self._create(payload or {})
        if method == "DELETE":
            self.docs.pop(path.rstrip("/").rsplit("/", 1)[-1], None)
            return 200, {}
        if "/shards/" in path:
            job = _query(path, "job")
            shard = path.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
            return 200, {"outputs": [f"gs://local-fake/{job}/shard{shard}"], "verified": True}
        if path.endswith("/resources"):
            return 200, {"resources": [dict(doc) for doc in self.docs.values()]}
        doc = self.docs.get(path.rstrip("/").rsplit("/", 1)[-1])
        if doc is None:
            return 404, {}
        viewed = dict(doc)
        viewed["status"] = self._next_status()
        return 200, viewed

    def _create(self, body: Mapping[str, object]) -> dict[str, object]:
        self._seq += 1
        doc: dict[str, object] = {
            "resource_id": f"gcp-r{self._seq}",
            "surface": body.get("surface", ""),
            "region": body.get("region", ""),
            "labels": dict(body.get("labels") or {}),
            "status": "running",
            "capabilityOverride": bool(body.get("capabilityOverride")),
        }
        self.docs[str(doc["resource_id"])] = doc
        return dict(doc)

    def _next_status(self) -> str:
        if len(self.statuses) > 1:
            return self.statuses.pop(0)
        return self.statuses[0] if self.statuses else "running"


class GcpAdapter:
    """Cloud Run, Cloud Run Jobs, and GCE. ``live=True`` is refused."""

    name = "gcp"

    def __init__(self, transport: GcpTransport, *, project: str = "local-project", live: bool = False) -> None:
        if live:
            raise RuntimeError("GcpAdapter refuses live calls; this build is not live-smoked")
        if not project or "/" in project:
            raise ValueError("project must be a plain id, not a credential or path")
        self._transport = transport
        self._project = project
        self._manifest = gcp_manifest()

    def capabilities(self) -> CapabilityManifest:
        return self._manifest

    def plan(self, spec: JobSpec) -> Plan:
        chosen = route(spec)
        kind = spec.resources.gpu_class or "cpu"
        startup = 120.0 if chosen.surface == "gce" else 30.0
        return Plan(self.name, chosen.mode, spec.placement.region, kind, est_startup_s=startup, notes=chosen.notes)

    def submit(self, ctx: AttemptContext) -> SubmitReceipt:
        spec = ctx.spec
        spec.validate()
        if spec.placement.provider != self.name:
            raise SubmitRejected(f"placement provider is {spec.placement.provider!r}, not gcp")
        if spec.storage is not StorageMethod.BUCKET:
            raise SubmitRejected("GCP v1 stages through a bucket")
        chosen = route(spec)
        if chosen.refused:
            raise SubmitRejected(chosen.notes[0] if chosen.notes else "placement refused")
        existing = self._owned_with_key(ctx)
        if existing:
            return SubmitReceipt(tuple(existing))
        body = self._body(ctx, chosen)
        try:
            status, payload = self._transport.exchange("POST", self._create_path(chosen, spec), body)
        except TimeoutError as exc:
            raise AmbiguousSubmit(str(exc)) from exc
        self._raise_for_status(status, payload)
        return SubmitReceipt((self._ref(payload, spec.placement.region),))

    def observe(self, ctx: AttemptContext, resources: Sequence[ResourceRef]) -> Observation:
        found: list[Mapping[str, object]] = []
        for ref in resources:
            status, body = self._fetch(ref.resource_id)
            if status == 200:
                found.append(body)
        if not found:
            return Observation(ProviderStatus.NOT_FOUND)
        body = found[0]
        provider_status = _STATUS.get(str(body.get("status", "running")), ProviderStatus.FAILED)
        shard_state = ShardStatus.SUCCEEDED if provider_status is ProviderStatus.SUCCEEDED else ShardStatus.RUNNING
        if provider_status in (ProviderStatus.FAILED, ProviderStatus.PREEMPTED):
            shard_state = ShardStatus.FAILED
        shards = {index: shard_state for index in ctx.shard_indices}
        structural = provider_status is ProviderStatus.FAILED and bool(body.get("capabilityOverride"))
        return Observation(provider_status, shards, structural=structural)

    def collect(self, ctx: AttemptContext, shard_index: int) -> CollectResult:
        path = f"{LOCAL_PREFIX}resources/shards/{shard_index}?job={ctx.job_id}"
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
        status, body = self._transport.exchange("GET", f"{LOCAL_PREFIX}projects/{self._project}/resources", None)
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

    def _body(self, ctx: AttemptContext, chosen: _Route) -> dict[str, object]:
        spec = ctx.spec
        limit = self._manifest.task_limit_s(chosen.mode, spec.resources.needs_gpu)
        if chosen.surface == "cloud_run_service":
            limit = CLOUD_RUN_SERVICE_TIMEOUT_S
        return {
            "surface": chosen.surface,
            "project": self._project,
            "region": spec.placement.region,
            "labels": dict(ctx.tags),
            "image": spec.image,
            "taskTimeoutS": limit,
            "shards": list(ctx.shard_indices),
            "gpu": spec.resources.gpu_class if spec.resources.needs_gpu else None,
            "spot": bool(spec.limits.spot_allowed) and chosen.surface == "gce",
            "capabilityOverride": chosen.override,
        }

    def _create_path(self, chosen: _Route, spec: JobSpec) -> str:
        return f"{LOCAL_PREFIX}projects/{self._project}/locations/{spec.placement.region}/{chosen.surface}"

    def _fetch(self, resource_id: str) -> tuple[int, Mapping[str, object]]:
        return self._transport.exchange("GET", f"{LOCAL_PREFIX}resources/{resource_id}", None)

    def _owned_with_key(self, ctx: AttemptContext) -> list[ResourceRef]:
        key = ctx.idempotency_key
        return [ref for ref in self.list_owned_resources(ctx.owner) if ref.tags.get("it-idem") == key]

    def _ref(self, doc: Mapping[str, object], region: str) -> ResourceRef:
        labels = doc.get("labels") if isinstance(doc.get("labels"), Mapping) else {}
        kind = "instance" if doc.get("surface") == "gce" else "job"
        return ResourceRef(self.name, kind, str(doc.get("resource_id", "")), region, dict(labels))

    def _raise_for_status(self, status: int, payload: Mapping[str, object]) -> None:
        if status < 400:
            return
        message = str(payload.get("message") or payload.get("error") or f"HTTP {status}")
        if status == 429:
            url = str(payload.get("quota_url") or QUOTA_URL)
            raise QuotaExceeded(message, url)
        if status in (409, 503):
            raise OutOfStock(message)
        raise SubmitRejected(message)


def _query(path: str, name: str) -> str:
    query = path.split("?", 1)[1] if "?" in path else ""
    for part in query.split("&"):
        key, _, value = part.partition("=")
        if key == name:
            return value
    return ""
