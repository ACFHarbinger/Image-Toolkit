"""Cancel must not report a successful merge if the stitch still finished."""

from __future__ import annotations

from pathlib import Path

from gui.src.helpers.base import BaseQThreadWorker
from gui.src.helpers.core import merge_worker as merge_worker_mod
from gui.src.helpers.core.merge_worker import MergeWorker


def _config(output_path: Path) -> dict:
    return {
        "output_path": str(output_path),
        "direction": "panorama",
        "input_path": [str(output_path.parent / "a.png"), str(output_path.parent / "b.png")],
        "spacing": 0,
        "align_mode": "Default (Top/Center)",
        "grid_size": None,
        "input_formats": ["png"],
    }


def test_cancel_during_stitch_discards_output_and_returns_none(tmp_path, q_app, monkeypatch):
    output_path = tmp_path / "merged.png"
    worker = MergeWorker(_config(output_path))

    def fake_merge(cls, image_paths, output_path, **_kwargs):  # noqa: ARG001
        Path(output_path).write_bytes(b"stitched")
        worker.cancel()

    monkeypatch.setattr(merge_worker_mod.ImageMerger, "merge_images", classmethod(fake_merge))

    assert worker._execute() is None
    assert not output_path.exists()


def test_uncancelled_merge_keeps_the_output_path(tmp_path, q_app, monkeypatch):
    output_path = tmp_path / "merged.png"
    worker = MergeWorker(_config(output_path))

    def fake_merge(cls, image_paths, output_path, **_kwargs):  # noqa: ARG001
        Path(output_path).write_bytes(b"stitched")

    monkeypatch.setattr(merge_worker_mod.ImageMerger, "merge_images", classmethod(fake_merge))

    assert worker._execute() == str(output_path)
    assert output_path.exists()


def test_base_worker_emits_none_when_cancelled_during_execute(q_app):
    class Worker(BaseQThreadWorker):
        def _execute(self) -> object:
            self.cancel()
            return "/tmp/frr3s6hf.png"

    results: list[object] = []
    worker = Worker()
    worker.finished.connect(results.append)
    worker.run()
    assert results == [None]
