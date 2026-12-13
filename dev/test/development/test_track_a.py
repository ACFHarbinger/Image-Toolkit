"""Tests for A2/A5: export, diff, sidecar index, RSS, manifest, resolve-offset."""

from __future__ import annotations

import json
from pathlib import Path

from tool import (
    WorkspaceStore,
    diff_sessions,
    export_session,
    format_diff,
    rss_trajectory,
)
from tool.debug import Session
from tool.host.index import build_index, write_index


def _write_session(path: Path, events: list) -> Path:
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return path


def _ev(t, category, event, tid=1, tname="Main", **fields):
    base = {"t": t, "category": category, "event": event, "tid": tid, "tname": tname}
    base.update(fields)
    return base


class TestExport:
    def test_json(self, tmp_path):
        s = Session.open(_write_session(tmp_path / "telemetry-1.jsonl", [_ev(1.0, "a", "x.start")]))
        text = export_session(s, fmt="json")
        data = json.loads(text)
        assert data["pid"] == 1
        assert data["events"] == 1
        assert len(data["spans"]) == 1

    def test_csv(self, tmp_path):
        s = Session.open(_write_session(tmp_path / "telemetry-1.jsonl", [_ev(1.0, "a", "x")]))
        text = export_session(s, fmt="csv")
        assert "t,pid,tid,tname,category,event" in text

    def test_html(self, tmp_path):
        s = Session.open(_write_session(tmp_path / "telemetry-1.jsonl", [_ev(1.0, "a", "x.start")]))
        text = export_session(s, fmt="html")
        assert "<table>" in text
        assert "x.start" in text

    def test_export_to_file(self, tmp_path):
        s = Session.open(_write_session(tmp_path / "telemetry-1.jsonl", [_ev(1.0, "a", "x")]))
        out = tmp_path / "out.json"
        export_session(s, fmt="json", out=out)
        assert json.loads(out.read_text())["pid"] == 1

    def test_unknown_format(self, tmp_path):
        s = Session.open(_write_session(tmp_path / "telemetry-1.jsonl", [_ev(1.0, "a", "x")]))
        import pytest

        with pytest.raises(ValueError):
            export_session(s, fmt="yaml")


class TestDiff:
    def test_event_set_delta(self, tmp_path):
        a = Session.open(
            _write_session(tmp_path / "telemetry-1.jsonl", [_ev(1.0, "a", "x.start"), _ev(2.0, "a", "x.end")])
        )
        b = Session.open(
            _write_session(
                tmp_path / "telemetry-2.jsonl", [_ev(1.0, "a", "x.start"), _ev(2.0, "a", "x.end"), _ev(3.0, "b", "new")]
            )
        )
        d = diff_sessions(a, b)
        assert d["event_count_delta"] == 1
        assert "b/new" in d["only_in_b"]

    def test_format_diff(self, tmp_path):
        a = Session.open(_write_session(tmp_path / "telemetry-1.jsonl", [_ev(1.0, "a", "x")]))
        b = Session.open(_write_session(tmp_path / "telemetry-2.jsonl", [_ev(1.0, "a", "x"), _ev(2.0, "a", "y")]))
        text = format_diff(diff_sessions(a, b))
        assert "diff pid 1 -> 2" in text


class TestRss:
    def test_trajectory(self, tmp_path):
        s = Session.open(
            _write_session(
                tmp_path / "telemetry-1.jsonl",
                [_ev(1.0, "lifecycle", "snap", rss_mb=100.0), _ev(2.0, "lifecycle", "snap", rss_mb=200.0)],
            )
        )
        assert rss_trajectory(s) == [(1.0, 100.0), (2.0, 200.0)]


class TestSidecarIndex:
    def test_build_and_write(self, tmp_path):
        tel = tmp_path / "telemetry"
        tel.mkdir()
        _write_session(tel / "telemetry-7.jsonl", [_ev(1.0, "a", "x")])
        store = WorkspaceStore(root=tmp_path / "ws", telemetry_dir=tel)
        index = build_index(store)
        assert 7 in index
        assert index[7]["events"] == 1
        path = write_index(store)
        assert path.name == "index.json"
        assert json.loads(path.read_text())[str(7)]["events"] == 1


class TestManifest:
    def test_investigation_writes_manifest(self, tmp_path):
        store = WorkspaceStore(root=tmp_path)
        inv = store.create_investigation("bug-a")
        inv.append_note("hi", "deepseek")
        manifest = json.loads((inv.root / "manifest.json").read_text())
        assert manifest["name"] == "bug-a"
        assert manifest["note_count"] == 1
        assert manifest["format"] == "tool.investigation"


class TestResolveOffset:
    def test_extract_frames_from_hs_err(self, tmp_path):
        try:
            from resolve_qt_offset import extract_frames_from_hs_err
        except ImportError:
            from debug.resolve_qt_offset import extract_frames_from_hs_err

        hs = tmp_path / "hs_err.log"
        hs.write_text("Problematic frame: C [libQt6Core.so.6+0x1e74d5]\n")
        frames = extract_frames_from_hs_err(hs)
        assert ("libQt6Core.so.6", 0x1E74D5) in frames

    def test_missing_library_reports_error(self, capsys):
        from tool.cli import track_a

        track_a._print_resolved("libDoesNotExist.so.1", 0x1234)
        err = capsys.readouterr().err
        assert "Could not find" in err


def _scan_window(t0, t1, worker, event="scan_dir"):
    return [
        _ev(t0, "scanner", f"{event}.start", img_thread=worker),
        _ev(t1, "scanner", f"{event}.end", img_thread=worker),
    ]


class TestDiffA5:
    def test_human_output_is_one_line_per_fact(self, tmp_path, capsys):
        from tool.devtool import main as cli_main

        a = _write_session(tmp_path / "telemetry-1.jsonl", [_ev(1.0, "a", "x")])
        b = _write_session(tmp_path / "telemetry-2.jsonl", [_ev(1.0, "a", "x"), _ev(2.0, "a", "y")])
        assert cli_main(["diff", str(a), str(b)]) == 0
        lines = capsys.readouterr().out.splitlines()
        assert lines[0] == "diff pid 1 -> 2"
        assert lines[1].strip().startswith("events: 1 -> 2")
        assert "  only in b:" in lines
        assert "    a/y x1" in lines

    def test_collisions_compare_by_event_not_worker(self, tmp_path):
        # Same scan collision in both runs (different worker ids and times),
        # plus a scan-vs-thumbnail collision that only b has.
        a = Session.open(
            _write_session(tmp_path / "telemetry-1.jsonl", _scan_window(0.1, 0.5, 101) + _scan_window(0.2, 0.6, 102))
        )
        b_events = _scan_window(1.1, 1.5, 201) + _scan_window(1.2, 1.6, 202) + _scan_window(1.3, 1.4, 203, "thumb")
        b = Session.open(_write_session(tmp_path / "telemetry-2.jsonl", sorted(b_events, key=lambda e: e["t"])))
        d = diff_sessions(a, b)
        coll = d["collisions"]
        assert coll["a"] == 1
        assert coll["b"] == 3
        assert coll["new_in_b"] == ["scan_dir.start panel=None <-> thumb.start panel=None"]
        assert coll["resolved_in_b"] == []
        text = format_diff(d)
        assert "  collisions: 1 -> 3" in text.splitlines()
        assert "new in b: scan_dir.start panel=None <-> thumb.start panel=None" in text

    def test_span_timing_deltas(self, tmp_path):
        a = Session.open(
            _write_session(tmp_path / "telemetry-1.jsonl", [_ev(1.0, "a", "x.start"), _ev(2.0, "a", "x.end")])
        )
        b = Session.open(
            _write_session(tmp_path / "telemetry-2.jsonl", [_ev(1.0, "a", "x.start"), _ev(1.5, "a", "x.end")])
        )
        d = diff_sessions(a, b)
        assert d["span_timing"]["a/x"] == {
            "a_n": 1,
            "b_n": 1,
            "a_mean_ms": 1000.0,
            "b_mean_ms": 500.0,
            "delta_ms": -500.0,
        }
        assert "    a/x: 1000.0ms -> 500.0ms (-500.0ms)" in format_diff(d).splitlines()


def _rss_session(path: Path, wall0: float, values: list) -> Path:
    events = [_ev(float(i), "startup", "lifecycle.snapshot", wall=wall0 + i, rss_mb=v) for i, v in enumerate(values)]
    return _write_session(path, events)


class TestInvestigationRss:
    def test_orders_sessions_by_wall_clock(self, tmp_path):
        from tool.queries import rss_across

        later = Session.open(_rss_session(tmp_path / "telemetry-2.jsonl", 2_000.0, [150.0, 300.0]))
        earlier = Session.open(_rss_session(tmp_path / "telemetry-1.jsonl", 1_000.0, [100.0, 120.0]))
        no_wall = Session.open(_write_session(tmp_path / "telemetry-3.jsonl", [_ev(0.0, "a", "snap", rss_mb=50.0)]))
        report = rss_across([no_wall, later, earlier])
        assert [r["pid"] for r in report["sessions"]] == [1, 2, 3]
        assert report["sessions"][0]["points"][1] == {"t": 1.0, "wall": 1_001.0, "rss_mb": 120.0}
        assert report["peak_mb"] == 300.0
        assert report["peak_session"].endswith("telemetry-2.jsonl")
        assert report["samples"] == 5

    def test_cli_and_mcp_over_an_investigation(self, tmp_path, capsys):
        from tool.devtool import main as cli_main
        from tool.mcp import McpServer

        tel = tmp_path / "tel"
        tel.mkdir()
        store = WorkspaceStore(root=tmp_path / "ws")
        inv = store.create_investigation("leak")
        inv.link_session(str(_rss_session(tel / "telemetry-2.jsonl", 2_000.0, [150.0, 300.0])))
        inv.link_session(str(_rss_session(tel / "telemetry-1.jsonl", 1_000.0, [100.0, 120.0])))
        inv.link_session(str(tel / "telemetry-9.jsonl"))  # pruned since

        assert cli_main(["--workspace", str(store.root), "rss", "leak", "--json"]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["investigation"] == "leak"
        assert (report["first_mb"], report["last_mb"], report["growth_mb"]) == (100.0, 300.0, 200.0)
        assert report["missing"] == [str(tel / "telemetry-9.jsonl")]

        assert cli_main(["--workspace", str(store.root), "rss", "leak"]) == 0
        text = capsys.readouterr().out
        assert "RSS across 2 session(s) of investigation leak, 4 sample(s)" in text
        assert "growth +200.0 MB" in text

        server = McpServer(store)
        result = server.call_tool("investigation_rss", {"investigation": "leak"})
        assert not result["isError"]
        assert "peak 300.0 MB in telemetry-2.jsonl" in result["content"][0]["text"]
        assert server.call_tool("investigation_rss", {"investigation": "nope"})["isError"]
