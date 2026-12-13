"""Sampler controls for Auto (#1143) and flicker reduction (#1142)."""

from __future__ import annotations

import pytest

from gui.src.helpers.core.sampler_worker import SamplerWorker
from gui.src.tabs.core.sampler_subtab import SamplerSubTab, _ui_builder


@pytest.mark.gui
def test_auto_is_first_and_lanczos_stays_selected(q_app, monkeypatch) -> None:
    monkeypatch.setattr(_ui_builder, "_stored_temporal", lambda: "flow_anime")
    tab = SamplerSubTab()
    assert tab.algorithm_combo.itemData(0) == "auto"
    assert tab.algorithm_combo.itemText(0) == "Auto (recommended)"
    assert tab.algorithm_combo.currentData() == "lanczos"
    modes = [tab.temporal_combo.itemData(i) for i in range(tab.temporal_combo.count())]
    assert modes == ["off", "flow", "flow_anime"]
    assert tab.temporal_combo.currentData() == "flow_anime"


@pytest.mark.gui
def test_collected_config_carries_auto_and_temporal(q_app, monkeypatch) -> None:
    monkeypatch.setattr(_ui_builder, "_stored_temporal", lambda: "off")
    tab = SamplerSubTab()
    tab.algorithm_combo.setCurrentIndex(0)
    tab.temporal_combo.setCurrentIndex(tab.temporal_combo.findData("flow"))
    monkeypatch.setattr(tab, "_collect_paths", lambda: ["clip.gif"])
    config = tab._collect_config(False)
    assert config["algorithm"] == "auto"
    assert config["temporal"] == "flow"


def test_registry_params_forward_temporal(monkeypatch, tmp_path) -> None:
    config = {"algorithm": "auto", "scale_mode": "factor", "scale_factor": 2, "temporal": "flow"}
    params = SamplerWorker(config)._registry_params(8, 8)
    assert params["algorithm"] == "auto"
    assert params["temporal"] == "flow"
    assert "temporal" not in SamplerWorker({"algorithm": "lanczos"})._registry_params(8, 8)

    seen: dict = {}
    from middleware.src.services.media.gif_upscale import pipeline

    def fake(_in, _out, request):
        seen.update(request)
        return {"success": True, "message": "ok"}

    monkeypatch.setattr(pipeline, "resample_gif", fake)
    source = tmp_path / "clip.gif"
    from PIL import Image

    Image.new("RGB", (8, 8)).save(source)
    worker = SamplerWorker(config)
    assert worker._resample_gif(str(source), str(tmp_path / "out.gif"), None) is True
    assert seen["temporal"] == "flow"
