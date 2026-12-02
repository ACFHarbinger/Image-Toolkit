"""C3 (#1161, D9, D17, D18): the GIF Resample group in Settings. Offscreen.

The device store is a JSON file under ``tmp_path``. Each read builds a new
service, the way the Sampler window and the GIF pipeline do.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest
from gui.src.tabs.core.sampler_subtab.no_gpu_window import NoGpuChoice, apply_no_gpu_choice, plan_slow_gif
from gui.src.windows.settings.settings_window import SettingsWindow
from gui.src.windows.window_service import WindowService
from middleware.src.services.media.gif_upscale import job_settings as gif_job
from middleware.src.settings.adapters import JsonFileStore
from middleware.src.settings.scopes import SettingScope
from middleware.src.settings.service import SettingsService

pytestmark = pytest.mark.gui


class _Vault:
    is_guest = True

    def __init__(self) -> None:
        self.data = {
            "account_name": "Guest",
            "theme": "dark",
            "active_tab_configs": {},
            "system_preference_profiles": {},
            "preferences": {},
        }

    def load_account_credentials(self) -> dict:
        return copy.deepcopy(self.data)

    def save_account_snapshot(self, credentials: dict) -> None:
        self.data = copy.deepcopy(credentials)


class _MainWindow:
    def __init__(self, vault) -> None:
        self.vault_manager = vault
        self.cached_creds: dict = {}

    def _refresh_account_credentials(self, credentials: dict) -> None:
        self.cached_creds = credentials

    def set_minimize_to_tray(self, *_a, **_k) -> None:
        pass

    def set_application_theme(self, *_a, **_k) -> None:
        pass

    def _apply_startup_preferences(self) -> None:
        pass

    def _apply_active_tab_configs(self, previous_configs=None) -> None:
        pass


@pytest.fixture
def device(tmp_path):
    path = tmp_path / "device.json"
    return lambda: SettingsService(stores={SettingScope.DEVICE: JsonFileStore(path)})


def _window(device, *, vault=True) -> SettingsWindow:
    store = _Vault() if vault else None
    window = SettingsWindow(window_service=WindowService(_MainWindow(store)), settings_factory=device)
    window.vault_manager = store
    window.current_account_name = "Guest"
    return window


def _gif_config() -> dict:
    return {"files_to_process": ["clip.gif"], "scale_mode": "factor", "scale_factor": 2}


def _long_estimate(*_args, **_kwargs):
    return SimpleNamespace(total_s=600.0, path="timed cpu lanczos", workers=1)


def test_do_not_ask_again_can_be_turned_back_on(q_app, device) -> None:
    apply_no_gpu_choice({}, NoGpuChoice("continue", None, True), device())
    assert device().get(gif_job.NO_GPU_PROMPT_KEY) is False
    off = plan_slow_gif(_gif_config(), probe=lambda: (False, "cpu"), settings=device(), estimate_fn=_long_estimate)
    assert off.action == "start"

    window = _window(device)
    assert window.gif_no_gpu_prompt_check.isChecked() is False
    assert window.gif_no_gpu_threshold_spinbox.isEnabled() is False
    window.gif_no_gpu_prompt_check.setChecked(True)
    assert window._has_unsaved_settings() is True
    window._update_settings_logic()

    assert device().get(gif_job.NO_GPU_PROMPT_KEY) is True
    on = plan_slow_gif(_gif_config(), probe=lambda: (False, "cpu"), settings=device(), estimate_fn=_long_estimate)
    assert on.action == "prompt"


def test_threshold_and_switches_round_trip(q_app, device) -> None:
    window = _window(device)
    window.gif_no_gpu_threshold_spinbox.setValue(300)
    window.gif_mode_combo.setCurrentIndex(window.gif_mode_combo.findData("fast"))
    window.gif_workers_spinbox.setValue(4)
    window.gif_palette_mode_combo.setCurrentIndex(window.gif_palette_mode_combo.findData("libimagequant"))
    window.gif_dering_spinbox.setValue(0.5)
    window.gif_vram_cap_spinbox.setValue(6.0)
    window.gif_devices_edit.setText("1, 0, 1")
    window._update_settings_logic()

    stored = device()
    assert gif_job.no_gpu_threshold_s(stored) == 300
    request = gif_job.with_job_settings({}, stored)
    assert request["quality"] == "fast"
    assert request["workers"] == 4
    assert request["palette_mode"] == "libimagequant"
    assert request["dering_strength"] == 0.5
    assert request["vram_cap_gb"] == 6.0
    assert request["allow_devices"] == [1, 0]

    again = _window(device)
    assert again.gif_no_gpu_threshold_spinbox.value() == 300
    assert again.gif_mode_combo.currentData() == "fast"
    assert again.gif_devices_edit.text() == "1, 0"
    assert again._has_unsaved_settings() is False


def test_save_keeps_a_count_the_sampler_stored_meanwhile(q_app, device) -> None:
    window = _window(device)
    assert window.gif_workers_spinbox.value() == 1
    apply_no_gpu_choice({}, NoGpuChoice("workers", 3, False), device())
    window.gif_no_gpu_threshold_spinbox.setValue(90)
    window._update_settings_logic()

    stored = device()
    assert stored.get(gif_job.WORKERS_KEY) == 3
    assert stored.get(gif_job.NO_GPU_THRESHOLD_KEY) == 90


def test_a_failed_vault_save_writes_no_device_keys(q_app, device) -> None:
    window = _window(device, vault=False)
    window.gif_no_gpu_threshold_spinbox.setValue(45)
    window._update_settings_logic()
    assert device().contains(gif_job.NO_GPU_THRESHOLD_KEY) is False


def test_reset_shows_defaults_and_reload_reads_the_store(q_app, device) -> None:
    store = device()
    store.set(gif_job.NO_GPU_PROMPT_KEY, False)
    store.set(gif_job.WORKERS_KEY, 6)
    window = _window(device)
    window.reset_settings()
    assert window.gif_no_gpu_prompt_check.isChecked() is True
    assert window.gif_no_gpu_threshold_spinbox.value() == gif_job.DEFAULT_NO_GPU_THRESHOLD_S
    assert window.gif_workers_spinbox.value() == 1
    assert window.gif_devices_edit.text() == ""

    device().set(gif_job.WORKERS_KEY, 8)
    window.reload_settings(show_msg=False)
    assert window.gif_workers_spinbox.value() == 8
    assert window.gif_no_gpu_prompt_check.isChecked() is False
    assert window._has_unsaved_settings() is False
