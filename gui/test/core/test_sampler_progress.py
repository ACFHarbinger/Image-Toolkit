"""The Sampler's per-file progress bar."""

from __future__ import annotations

from gui.src.helpers.core.sampler_worker import SamplerWorker, _stage_text


def test_a_later_stage_with_a_lower_range_does_not_rewind_the_bar():
    worker = SamplerWorker({})
    ticks: list[int] = []
    texts: list[str] = []
    worker.progress_update.connect(lambda done, _total: ticks.append(done))
    worker.stage_update.connect(texts.append)
    progress = worker._make_progress(0, 1)
    progress("scale", 2, 2)
    progress("palette", 0, 1)  # in-memory GIFs build the palette after scaling
    progress("encode", 1, 2)
    assert ticks == sorted(ticks)
    assert ticks[0] == 90
    assert texts[1] == _stage_text("palette", 0, 1) == "Building palette"
