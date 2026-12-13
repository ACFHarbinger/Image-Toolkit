"""list_resample_algorithms projects the registry and the weights policy (#1144).

The registry listing is patched, so this does not import neural weights or download them.
"""

from __future__ import annotations

from pathlib import Path

from middleware.src.services.media import subtabs
from middleware.src.settings.adapters import JsonFileStore, MemoryStore
from middleware.src.settings.scopes import SettingScope
from middleware.src.settings.service import SettingsService


def _service(tmp_path: Path) -> SettingsService:
    return SettingsService(
        stores={
            SettingScope.DEVICE: JsonFileStore(tmp_path / "device.json"),
            SettingScope.ACCOUNT: MemoryStore(),
            SettingScope.SESSION: MemoryStore(),
        }
    )


def test_list_keeps_the_reason_and_defaults_the_policy(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("IMAGE_TOOLKIT_GIF_UPSCALE_WEIGHTS_POLICY", raising=False)
    service = _service(tmp_path)
    monkeypatch.setattr(subtabs, "settings_service", lambda: service)

    def fake_list() -> list[dict]:
        return [
            {
                "id": "realesrgan-anime-6b",
                "content": "anime",
                "kind": "neural",
                "available": False,
                "reason": "weights are not cached and gif_upscale.weights_policy is offline.",
                "containers": ["gif", "still"],
                "supports_scale": [4.0],
            },
            {
                "id": "hat",
                "content": "realistic",
                "kind": "neural",
                "available": False,
                "reason": "",
            },
        ]

    monkeypatch.setattr(
        "middleware.src.services.media.gif_upscale.pipeline.list_algorithms",
        fake_list,
    )
    listed = subtabs.list_resample_algorithms()
    assert listed["success"] is True
    assert listed["weights_policy"] == "on_demand"
    rows = {row["id"]: row for row in listed["algorithms"]}
    assert "lanczos" not in rows
    assert rows["realesrgan-anime-6b"]["reason"] == (
        "weights are not cached and gif_upscale.weights_policy is offline."
    )
    assert rows["realesrgan-anime-6b"]["available"] is False
    assert "supports_scale" not in rows["realesrgan-anime-6b"]
    assert rows["hat"]["reason"] == "hat is unavailable."

    saved = subtabs.set_weights_policy({"weights_policy": "offline"})
    assert saved == {"success": True, "weights_policy": "offline"}
    assert service.get("gif_upscale.weights_policy") == "offline"
    assert subtabs.list_resample_algorithms()["weights_policy"] == "offline"

    rejected = subtabs.set_weights_policy({"weights_policy": "sometimes"})
    assert rejected["success"] is False
    assert service.get("gif_upscale.weights_policy") == "offline"


def test_set_weights_policy_does_not_list_or_download(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("IMAGE_TOOLKIT_GIF_UPSCALE_WEIGHTS_POLICY", raising=False)
    monkeypatch.setattr(subtabs, "settings_service", lambda: _service(tmp_path))

    def explode() -> list[dict]:
        raise AssertionError("setting the policy must not list algorithms")

    monkeypatch.setattr(
        "middleware.src.services.media.gif_upscale.pipeline.list_algorithms",
        explode,
    )
    assert subtabs.set_weights_policy({"weights_policy": "prefetch_all"})["weights_policy"] == "prefetch_all"
