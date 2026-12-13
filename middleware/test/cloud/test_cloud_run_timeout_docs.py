"""The roadmap keeps the Cloud Run limits re-read on 2026-12-05."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_cloud_run_limits_match_the_2026_12_05_reading() -> None:
    roadmap = (ROOT / "docs/moon/roadmaps/cloud_jobs.md").read_text(encoding="utf-8")
    row = next(line for line in roadmap.splitlines() if line.startswith("| GCP |"))
    assert "≤ 1 h" not in row
    assert "60 minutes" in row
    assert "12 hours" in row
    assert "168 hours" in row

    azure = next(line for line in roadmap.splitlines() if line.startswith("| Azure |"))
    assert "apps, not Jobs" not in azure
    assert "serverless GPU is GA" in azure
    assert "does not query quota" in azure

    report = (ROOT / ".agent/reports/team/cloud_jobs_service_2026-10-19.md").read_text(encoding="utf-8")
    assert "superseded 2026-12-05" in report
    assert "services 60 minutes, GPU jobs 12 hours" in report
    assert "can be selected on a job" in report
