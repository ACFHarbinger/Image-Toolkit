"""The live_cloud marker stays off unless someone passes --live-cloud (#846).

The sentinel does not call a provider. Default pytest skips it.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SENTINEL = "middleware/test/cloud/test_live_cloud_marker.py::test_live_smoke_is_opt_in_only"


@pytest.mark.live_cloud
def test_live_smoke_is_opt_in_only() -> None:
    """Collected only with --live-cloud. No network and no provider SDK."""
    assert True


def test_live_cloud_flag_defaults_off(pytestconfig: pytest.Config) -> None:
    assert pytestconfig.getoption("--live-cloud") is False
    markers = pytestconfig.getini("markers")
    assert any(str(line).startswith("live_cloud:") for line in markers)


def test_default_pytest_skips_the_sentinel() -> None:
    completed = _pytest(SENTINEL)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "skipped" in completed.stdout


def test_opt_in_runs_the_sentinel_without_a_provider() -> None:
    completed = _pytest(SENTINEL, "--live-cloud")
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "passed" in completed.stdout


def _pytest(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", *args, "-q", "--tb=line", "-p", "no:cacheprovider"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
