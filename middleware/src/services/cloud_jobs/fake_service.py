"""Fake cloud service factory for Gate B-compliant execution and tests (#850 / #1109)."""

from __future__ import annotations

import datetime as _dt
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any

from middleware.src.cloud.cost import ComputePrice, PriceCatalogue
from middleware.src.cloud.engine import EngineSettings, JobEngine
from middleware.src.cloud.fakes import FakeProvider
from middleware.src.cloud.service import CloudJobService
from middleware.src.cloud.settings import CloudSettings
from middleware.src.cloud.store import CloudJobStore

_CATALOGUE = PriceCatalogue([
    ComputePrice("fake", "*", "instance", "cpu", 1.0, last_verified="2026-10-20"),
    ComputePrice("runpod", "*", "managed_batch", "cpu", 1.0, last_verified="2026-10-20"),
    ComputePrice("runpod", "*", "instance", "cpu", 1.0, last_verified="2026-10-20"),
    ComputePrice("aws", "*", "instance", "cpu", 1.0, last_verified="2026-10-20"),
])


class _SqliteCloudDb:
    """sqlite stand-in for ``backend.database.Database`` (no C++ extension)."""

    def __init__(self, path: str, *_args: object, **_kwargs: object) -> None:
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


def create_fake_cloud_service(
    store_path: Path | None = None,
    clock: Any = time.time,
) -> CloudJobService:
    """Create a CloudJobService backed by a temp sqlite store and FakeProvider."""
    if store_path is None:
        temp_dir = tempfile.mkdtemp(prefix="itk_fake_cloud_")
        store_path = Path(temp_dir) / "cloud_jobs.db"

    store = CloudJobStore.open(
        "fake-secret-key-32-chars-long!",
        "salt-0123456789ab",
        store_path,
        clock=clock,
        factory=_SqliteCloudDb,
    )
    store.clock = clock

    adapters = {
        "fake": FakeProvider(name="fake"),
        "runpod": FakeProvider(name="runpod"),
        "aws": FakeProvider(name="aws"),
    }

    engine = JobEngine(
        store=store,
        adapters=adapters,
        settings=EngineSettings(owner="sidecar"),
        clock=clock,
    )

    settings = CloudSettings(
        default_max_spend_usd=10.0,
        monthly_cap_usd=50.0,
    )

    return CloudJobService(
        engine=engine,
        settings=settings,
        catalogue=_CATALOGUE,
        clock=clock,
        today=lambda: _dt.date.today(),
    )


__all__ = ["create_fake_cloud_service"]
