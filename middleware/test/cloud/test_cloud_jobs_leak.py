"""Leak tags, orphan reporting, and the in-instance dead-man (#837).

The sweep reports. It does not delete. The engine case uses a sqlite stand-in
so it does not need the SQLCipher extension.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from middleware.src.cloud.adapter import (
    TAG_EXPIRES,
    TAG_JOB,
    TAG_OWNER,
    ResourceRef,
    SubmitReceipt,
)
from middleware.src.cloud.fakes import FakeProvider
from middleware.src.cloud.leak import (
    deadline_plan,
    deadline_seconds,
    deadman_should_stop,
    orphan_report,
    protection_record,
    tag_gaps,
)

NOW = 1_800_000_000.0
OWNER = "it-test"


def _ref(resource_id: str, **tags: str) -> ResourceRef:
    base = {TAG_JOB: "job-1", TAG_OWNER: OWNER, TAG_EXPIRES: str(int(NOW + 100))}
    base.update(tags)
    return ResourceRef("fake", "instance", resource_id, "fake-1", base)


def test_tag_gaps_flags_blank_and_non_numeric_expiry() -> None:
    assert tag_gaps({TAG_JOB: "job-1", TAG_OWNER: OWNER, TAG_EXPIRES: "12"}) == ()
    assert tag_gaps({TAG_JOB: "  ", TAG_OWNER: OWNER, TAG_EXPIRES: "nope"}) == (TAG_JOB, TAG_EXPIRES)


def test_orphan_report_classifies_without_dropping_inputs() -> None:
    live = _ref("live")
    expired = _ref("old", **{TAG_EXPIRES: str(int(NOW))})
    unknown = _ref("other", **{TAG_JOB: "missing"})
    foreign = _ref("theirs", **{TAG_OWNER: "someone-else"})
    naked = ResourceRef("fake", "instance", "naked", "fake-1", {})
    report = orphan_report(
        [live, expired, unknown, foreign, naked],
        frozenset({"job-1"}),
        NOW,
        OWNER,
    )
    assert [item.resource_id for item in report.kept] == ["live"]
    assert [(item.resource.resource_id, item.reason) for item in report.orphans] == [
        ("old", "expired"),
        ("other", "unknown-job"),
        ("theirs", "foreign-owner"),
        ("naked", "missing-tags"),
    ]


def test_deadline_tag_matches_the_attempt_context_truncation() -> None:
    assert deadline_seconds(100.9) == 100
    plan = deadline_plan(True, 100.9)
    assert plan.expires_at == 100
    assert plan.native is True
    assert plan.mechanism == "provider-deadline+deadman"
    assert deadline_plan(False, 100.9).mechanism == "deadman"


def test_deadman_stops_on_deadline_or_a_missed_heartbeat() -> None:
    assert deadman_should_stop(99, 100, 99, 10) is None
    assert deadman_should_stop(100, 100, 100, 10) == "expired"
    assert deadman_should_stop(50, 100, 30, 10) == "heartbeat-lost"
    assert deadman_should_stop(50, 100, None, 10) == "heartbeat-lost"
    with pytest.raises(ValueError):
        deadman_should_stop(50, 100, 50, -1)


def test_protection_record_names_untagged_resources() -> None:
    native = protection_record(True, NOW + 10.2, (_ref("ok"),))
    assert native["mechanism"] == "provider-deadline+deadman"
    assert native["expires_at"] == int(NOW + 10.2)
    assert native["untagged"] == []
    naked = ResourceRef("fake", "instance", "naked", "fake-1", {TAG_JOB: "job-1"})
    record = protection_record(False, NOW + 10, (_ref("ok"), naked))
    assert record["mechanism"] == "deadman"
    assert record["untagged"] == [
        {"resource_id": "naked", "missing": [TAG_OWNER, TAG_EXPIRES]},
    ]


class _StripTags(FakeProvider):
    def submit(self, ctx):
        receipt = super().submit(ctx)
        blank = tuple(replace(resource, tags={}) for resource in receipt.resources)
        for resource in blank:
            self._live[resource.resource_id] = resource
        return SubmitReceipt(blank)


class _MemoryDb:
    """sqlite stand-in for ``backend.database.Database`` so the sweep can run without the extension."""

    def __init__(self, path: str, *_args: object, **_kwargs: object) -> None:
        import sqlite3

        self._conn = sqlite3.connect(path)
        self._conn.row_factory = sqlite3.Row

    def query(self, sql: str, params: tuple = ()) -> list:
        return list(self._conn.execute(sql, params))

    def execute(self, sql: str, params: tuple = ()) -> None:
        self._conn.execute(sql, params)

    def executemany(self, sql: str, rows: list) -> None:
        self._conn.executemany(sql, rows)

    def apply_ddl(self, sql: str) -> None:
        self._conn.executescript(sql)

    def begin(self) -> None:
        self._conn.execute("BEGIN")

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    @property
    def in_transaction(self) -> bool:
        return self._conn.in_transaction

    def close(self) -> None:
        self._conn.close()


def test_engine_records_protection_and_sweep_does_not_teardown(tmp_path) -> None:
    from middleware.src.cloud.engine import EngineSettings, JobEngine
    from middleware.src.cloud.fakes import accept_unchecked, running
    from middleware.src.cloud.sharding import plan_extraction
    from middleware.src.cloud.spec import ExecutionMode, InputBlob, JobSpec, Placement, WorkloadKind
    from middleware.src.cloud.store import CloudJobStore

    class Clock:
        def __init__(self) -> None:
            self.t = NOW

        def __call__(self) -> float:
            return self.t

    clock = Clock()
    store = CloudJobStore.open(
        "secret-" + "x" * 32, "salt-0123456789ab", tmp_path / "jobs.db", clock=clock, factory=_MemoryDb,
    )
    try:
        provider = FakeProvider(timelines=[[running(total=1)]])
        provider.manifest = replace(provider.capabilities(), native_deadline=True)
        adapters = {provider.name: provider}
        engine = JobEngine(store, adapters, EngineSettings(owner=OWNER), clock=clock)
        blobs = [InputBlob(f"{i:064x}", 10, f"v{i}.mp4") for i in range(1)]
        shards, inputs = plan_extraction(blobs, 1, {"mode": "range", "fps": 12})
        spec = JobSpec(
            kind=WorkloadKind.EXTRACT,
            placement=Placement("fake", "fake-1", ExecutionMode.MANAGED_BATCH),
            shards=shards,
            inputs=inputs,
        )
        job = engine.submit(accept_unchecked(spec))
        engine.tick()
        events = store.jobs.events(job)
        protection = [event for event in events if event["type"] == "leak_protection"]
        assert protection[-1]["data"]["mechanism"] == "provider-deadline+deadman"
        assert protection[-1]["data"]["untagged"] == []
        assert provider.billable()

        clock.t = NOW + engine.settings.default_max_runtime_s + engine.settings.expiry_grace_s
        report = engine.sweep_orphans()
        assert [item.reason for item in report.orphans] == ["expired"]
        assert provider.billable()
        seen = [event for event in store.jobs.events(job) if event["type"] == "orphan_seen"]
        assert seen[-1]["data"]["reason"] == "expired"
        assert "teardown" not in provider.calls

        # list_owned filters on the owner tag, so a resource whose tags were
        # stripped is invisible to the sweep. The submit record is what catches it.
        stripped = _StripTags(name="stripped", timelines=[[running(total=1)]])
        adapters["stripped"] = stripped
        naked_spec = JobSpec(
            kind=WorkloadKind.EXTRACT,
            placement=Placement("stripped", "fake-1", ExecutionMode.MANAGED_BATCH),
            shards=shards,
            inputs=inputs,
        )
        naked_job = engine.submit(accept_unchecked(naked_spec))
        engine.step(naked_job)
        naked = [event for event in store.jobs.events(naked_job) if event["type"] == "leak_protection"]
        assert naked[-1]["data"]["untagged"]
        assert stripped.billable()
        assert "teardown" not in stripped.calls
    finally:
        store.close()
