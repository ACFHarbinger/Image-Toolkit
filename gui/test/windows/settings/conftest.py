"""Keep SettingsService's default JSON store out of the real ``~/.image-toolkit``.

SettingsWindow reads and writes the ``gif_upscale.*`` device keys through a
fresh ``SettingsService()`` unless a test injects ``settings_factory``.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolate_default_settings_store(tmp_path, monkeypatch):
    from middleware.src.settings import adapters, service

    root = tmp_path / "device-settings"
    monkeypatch.setattr(service, "default_store", lambda scope, base_dir=None: adapters.default_store(scope, root))
    return root
