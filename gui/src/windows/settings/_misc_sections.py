"""Simple settings sections with no dedicated logic beyond widget construction.

Extracted from ``settings_window.py``. GIF Resample is the exception: its
``gif_upscale.*`` keys are device settings, so it loads and saves them itself.
"""

from __future__ import annotations

import os
from typing import Any

import psutil
from middleware.src.services.media.gif_upscale import job_settings as gif_job
from middleware.src.web.clients.mal_dispatcher import MAL_FETCH_METHODS
from PySide6.QtCore import QRegularExpression
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QSpinBox,
    QWidget,
)

from gui.src.components.widgets.resource_simulator_dashboard import (
    ResourceSimulatorDashboard,
)
from gui.src.helpers.core._worker_rss_calibration import effective_per_worker_mib

# Matches the no-GPU window's worker spin box.
_GIF_MAX_WORKERS = 64
_GIF_MAX_THRESHOLD_S = 24 * 60 * 60


def _device_indexes(text: str) -> list[int]:
    """Comma-separated CUDA indexes, in order, without repeats. Blank means every device."""
    indexes: list[int] = []
    for part in text.split(","):
        part = part.strip()
        if part.isdigit() and int(part) not in indexes:
            indexes.append(int(part))
    return indexes


class _MiscSectionsMixin:
    """Builds the Gallery/Display, Media/Extractor, GIF Resample, MAL Auto-Fill, and Slideshow sections."""

    def _build_gallery_section(self) -> QGroupBox:
        gallery_groupbox = QGroupBox("Gallery and Display")
        gallery_groupbox.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        gallery_layout = QFormLayout(gallery_groupbox)
        gallery_layout.setContentsMargins(10, 10, 10, 10)

        self.thumbnail_size_spinbox = QSpinBox()
        self.thumbnail_size_spinbox.setRange(48, 512)
        self.thumbnail_size_spinbox.setSingleStep(16)
        self.thumbnail_size_spinbox.setValue(self.pref_thumbnail_size)
        self.thumbnail_size_spinbox.setToolTip(
            "Default thumbnail pixel size used across all gallery tabs (restart required)"
        )
        gallery_layout.addRow("Default Thumbnail Size (px):", self.thumbnail_size_spinbox)

        self.page_size_combo = QComboBox()
        self.page_size_combo.addItems(["50", "100", "150", "200", "300"])
        self.page_size_combo.setCurrentText(str(self.pref_page_size))
        self.page_size_combo.setToolTip("Default number of images loaded per gallery page (restart required)")
        gallery_layout.addRow("Default Gallery Page Size:", self.page_size_combo)

        self.confirm_deletions_check = QCheckBox("Require confirmation before deleting files")
        self.confirm_deletions_check.setChecked(self.pref_confirm_deletions)
        gallery_layout.addRow(self.confirm_deletions_check)

        self.send_to_trash_check = QCheckBox("Send deleted files to system trash instead of permanent removal")
        self.send_to_trash_check.setChecked(self.pref_send_to_trash)
        gallery_layout.addRow(self.send_to_trash_check)

        self.recursive_scan_check = QCheckBox("Enable recursive directory scanning")
        self.recursive_scan_check.setChecked(self.pref_recursive_scan)
        self.recursive_scan_check.setToolTip("When enabled, directory searches will walk through all subdirectories")
        gallery_layout.addRow(self.recursive_scan_check)

        return gallery_groupbox

    def _build_media_section(self) -> QGroupBox:
        media_groupbox = QGroupBox("Media Player and Extractor")
        media_groupbox.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        media_layout = QFormLayout(media_groupbox)
        media_layout.setContentsMargins(10, 10, 10, 10)

        self.extractor_seek_spinbox = QSpinBox()
        self.extractor_seek_spinbox.setRange(10, 5000)
        self.extractor_seek_spinbox.setSingleStep(10)
        self.extractor_seek_spinbox.setSuffix(" ms")
        self.extractor_seek_spinbox.setValue(self.pref_extractor_seek_ms)
        self.extractor_seek_spinbox.setToolTip(
            "Time interval to seek when using the mouse wheel or arrow keys in the Extractor tab"
        )
        media_layout.addRow("Extractor Seek Interval:", self.extractor_seek_spinbox)

        self.recent_extractions_spinbox = QSpinBox()
        self.recent_extractions_spinbox.setRange(1, 100)
        self.recent_extractions_spinbox.setValue(self.pref_recent_extractions_count)
        self.recent_extractions_spinbox.setToolTip("Number of most recent extraction configurations/parameters to save")
        media_layout.addRow("Recent Extractions Limit:", self.recent_extractions_spinbox)

        self.enable_queue_check = QCheckBox("Enable Extraction Queue")
        self.enable_queue_check.setToolTip(
            "Queue extraction requests sequentially instead of executing them immediately"
        )
        self.enable_queue_check.setChecked(self.pref_enable_extraction_queue)
        media_layout.addRow(self.enable_queue_check)

        self.parallel_extraction_processors_spinbox = QSpinBox()
        cpu_cap = max(1, os.cpu_count() or 1)
        # Also cap by memory: each worker needs ~PER_WORKER_RAM_MIB, and we keep
        # an OS/app reserve free (see #483 — the simulator used to green-light
        # counts that OOM the machine).
        try:
            _mem = psutil.virtual_memory()
            _rs = ResourceSimulatorDashboard
            _reserve = max(_rs.OS_RESERVE_MIN_GIB * 1024**3, int(_mem.total * _rs.OS_RESERVE_FRACTION))
            # #484: cap by the calibrated per-worker peak when runs have
            # been observed, else the validated static constant.
            _per = effective_per_worker_mib() * 1024**2
            mem_cap = max(1, int((_mem.available - _reserve - _rs.BASE_RAM_MIB * 1024**2) / _per))
        except Exception:
            mem_cap = cpu_cap
        self.parallel_extraction_processors_spinbox.setRange(1, max(1, min(cpu_cap, mem_cap)))
        self.parallel_extraction_processors_spinbox.setValue(
            min(self.pref_parallel_extraction_processors, self.parallel_extraction_processors_spinbox.maximum())
        )
        self.parallel_extraction_processors_spinbox.setToolTip(
            "Maximum processes used by parallel extraction queue execution.\n"
            f"Capped to {min(cpu_cap, mem_cap)} here: {cpu_cap} CPU / {mem_cap} by free RAM."
        )
        media_layout.addRow("Parallel Queue Processors:", self.parallel_extraction_processors_spinbox)

        self.resource_simulator_dashboard = ResourceSimulatorDashboard()
        self.parallel_extraction_resource_label = self.resource_simulator_dashboard.summary_label
        media_layout.addRow(self.resource_simulator_dashboard)
        self.enable_queue_check.toggled.connect(lambda _enabled: self._update_parallel_extraction_resource_estimate())
        self.parallel_extraction_processors_spinbox.valueChanged.connect(
            lambda _value: self._update_parallel_extraction_resource_estimate()
        )
        self._update_parallel_extraction_resource_estimate()

        self.extractor_time_format_combo = QComboBox()
        self.extractor_time_format_combo.addItems(["h:m:s", "m:s:ms", "microseconds", "milliseconds"])
        self.extractor_time_format_combo.setCurrentText(self.pref_extractor_time_format)
        self.extractor_time_format_combo.setToolTip(
            "Change how the video time in the extractor tab is displayed (e.g. h:m:s, m:s:ms, microseconds)"
        )
        media_layout.addRow("Extractor Time Display Format:", self.extractor_time_format_combo)

        self.extractor_encoder_threads_spinbox = QSpinBox()
        self.extractor_encoder_threads_spinbox.setRange(0, max(1, os.cpu_count() or 1))
        self.extractor_encoder_threads_spinbox.setSpecialValueText("0 (Auto)")
        self.extractor_encoder_threads_spinbox.setValue(self.pref_extractor_encoder_threads)
        self.extractor_encoder_threads_spinbox.setToolTip(
            "FFmpeg encoder thread count limit across extraction workers (0 = auto / unconstrained)"
        )
        media_layout.addRow("Encoder Threads Limit:", self.extractor_encoder_threads_spinbox)

        self.extractor_gif_max_colors_spinbox = QSpinBox()
        self.extractor_gif_max_colors_spinbox.setRange(16, 256)
        self.extractor_gif_max_colors_spinbox.setSingleStep(16)
        self.extractor_gif_max_colors_spinbox.setValue(self.pref_extractor_gif_max_colors)
        self.extractor_gif_max_colors_spinbox.setToolTip(
            "Maximum palette color count for GIF exports (16-256; lower reduces memory footprint and output size)"
        )
        media_layout.addRow("GIF Max Palette Colors:", self.extractor_gif_max_colors_spinbox)

        self.extractor_fps_clamp_spinbox = QSpinBox()
        self.extractor_fps_clamp_spinbox.setRange(0, 120)
        self.extractor_fps_clamp_spinbox.setSpecialValueText("0 (Unclamped)")
        self.extractor_fps_clamp_spinbox.setSuffix(" fps")
        self.extractor_fps_clamp_spinbox.setValue(self.pref_extractor_fps_clamp)
        self.extractor_fps_clamp_spinbox.setToolTip(
            "Maximum framerate cap applied to GIF and video exports (0 = unclamped)"
        )
        media_layout.addRow("Maximum Export Framerate:", self.extractor_fps_clamp_spinbox)

        return media_groupbox

    def _build_gif_resample_section(self) -> QGroupBox:
        """``gif_upscale.*`` device settings (D9, D17, D18) read by the Sampler and the GIF pipeline."""
        gif_groupbox = QGroupBox("GIF Resample")
        gif_groupbox.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        gif_layout = QFormLayout(gif_groupbox)
        gif_layout.setContentsMargins(10, 10, 10, 10)

        self.gif_no_gpu_prompt_check = QCheckBox("Warn before long CPU-only GIF jobs")
        self.gif_no_gpu_prompt_check.setToolTip(
            "Show the Sampler's no-GPU window. Unticked is the window's 'Do not ask again'."
        )
        gif_layout.addRow(self.gif_no_gpu_prompt_check)

        self.gif_no_gpu_threshold_spinbox = QSpinBox()
        self.gif_no_gpu_threshold_spinbox.setRange(1, _GIF_MAX_THRESHOLD_S)
        self.gif_no_gpu_threshold_spinbox.setSingleStep(30)
        self.gif_no_gpu_threshold_spinbox.setSuffix(" s")
        self.gif_no_gpu_threshold_spinbox.setToolTip("The window opens only when the CPU estimate is above this.")
        gif_layout.addRow("Warn Above Estimate:", self.gif_no_gpu_threshold_spinbox)
        self.gif_no_gpu_prompt_check.toggled.connect(self.gif_no_gpu_threshold_spinbox.setEnabled)

        self.gif_mode_combo = QComboBox()
        for mode in gif_job.MODES:
            self.gif_mode_combo.addItem(mode.capitalize(), mode)
        self.gif_mode_combo.setToolTip("Exact indexes against the full palette; balanced and fast use a lookup table.")
        gif_layout.addRow("Mode:", self.gif_mode_combo)

        self.gif_workers_spinbox = QSpinBox()
        self.gif_workers_spinbox.setRange(1, _GIF_MAX_WORKERS)
        self.gif_workers_spinbox.setToolTip(
            "Processes used to decode and encode one GIF. Above 1 together with the Sampler's\n"
            "Multi-core processing, a batch can run twice this many processes per file (D10)."
        )
        gif_layout.addRow("CPU Workers per GIF:", self.gif_workers_spinbox)

        self.gif_palette_mode_combo = QComboBox()
        for palette_mode in gif_job.PALETTE_MODES:
            self.gif_palette_mode_combo.addItem(palette_mode, palette_mode)
        gif_layout.addRow("Palette Method:", self.gif_palette_mode_combo)

        self.gif_dering_spinbox = QDoubleSpinBox()
        self.gif_dering_spinbox.setRange(0.0, 1.0)
        self.gif_dering_spinbox.setDecimals(2)
        self.gif_dering_spinbox.setSingleStep(0.05)
        gif_layout.addRow("Dering Strength:", self.gif_dering_spinbox)

        self.gif_vram_cap_spinbox = QDoubleSpinBox()
        self.gif_vram_cap_spinbox.setRange(0.0, 1024.0)
        self.gif_vram_cap_spinbox.setDecimals(1)
        self.gif_vram_cap_spinbox.setSingleStep(0.5)
        self.gif_vram_cap_spinbox.setSuffix(" GB")
        self.gif_vram_cap_spinbox.setSpecialValueText("0 (Free VRAM at start)")
        gif_layout.addRow("VRAM Cap per Job:", self.gif_vram_cap_spinbox)

        self.gif_devices_edit = QLineEdit()
        self.gif_devices_edit.setPlaceholderText("All devices")
        self.gif_devices_edit.setValidator(QRegularExpressionValidator(QRegularExpression(r"[0-9,\s]*")))
        self.gif_devices_edit.setToolTip("CUDA device indexes GIF jobs may use, e.g. 0, 1. Blank allows all.")
        gif_layout.addRow("CUDA Devices:", self.gif_devices_edit)

        self._load_gif_resample_settings()
        return gif_groupbox

    def _gif_settings(self) -> Any:
        """A fresh service per read or write: a JSON store caches its document,
        so a long-lived one would miss what the Sampler's window wrote."""
        factory = getattr(self, "settings_factory", None)
        if factory is not None:
            return factory()
        from middleware.src.settings.service import SettingsService

        return SettingsService()

    def _gif_resample_values(self) -> dict[str, Any]:
        return {
            gif_job.NO_GPU_PROMPT_KEY: self.gif_no_gpu_prompt_check.isChecked(),
            gif_job.NO_GPU_THRESHOLD_KEY: self.gif_no_gpu_threshold_spinbox.value(),
            gif_job.MODE_KEY: self.gif_mode_combo.currentData(),
            gif_job.WORKERS_KEY: self.gif_workers_spinbox.value(),
            gif_job.PALETTE_MODE_KEY: self.gif_palette_mode_combo.currentData(),
            gif_job.DERING_STRENGTH_KEY: round(self.gif_dering_spinbox.value(), 2),
            gif_job.VRAM_CAP_KEY: round(self.gif_vram_cap_spinbox.value(), 1),
            gif_job.DEVICES_KEY: _device_indexes(self.gif_devices_edit.text()),
        }

    def _show_gif_resample_values(self, values: dict[str, Any]) -> None:
        self.gif_no_gpu_prompt_check.setChecked(bool(values[gif_job.NO_GPU_PROMPT_KEY]))
        self.gif_no_gpu_threshold_spinbox.setEnabled(self.gif_no_gpu_prompt_check.isChecked())
        self.gif_no_gpu_threshold_spinbox.setValue(int(values[gif_job.NO_GPU_THRESHOLD_KEY]))
        mode = self.gif_mode_combo.findData(str(values[gif_job.MODE_KEY]).strip().lower())
        self.gif_mode_combo.setCurrentIndex(max(mode, 0))
        self.gif_workers_spinbox.setValue(int(values[gif_job.WORKERS_KEY]))
        palette = self.gif_palette_mode_combo.findData(str(values[gif_job.PALETTE_MODE_KEY]).strip().lower())
        self.gif_palette_mode_combo.setCurrentIndex(max(palette, 0))
        self.gif_dering_spinbox.setValue(float(values[gif_job.DERING_STRENGTH_KEY]))
        self.gif_vram_cap_spinbox.setValue(float(values[gif_job.VRAM_CAP_KEY]))
        devices = values[gif_job.DEVICES_KEY] or []
        self.gif_devices_edit.setText(", ".join(str(index) for index in devices))

    def _load_gif_resample_settings(self) -> None:
        service = self._gif_settings()
        stored = {definition.key: gif_job.read_setting(definition, service) for definition in gif_job.DEFINITIONS}
        self._show_gif_resample_values(stored)
        # Compare against what the widgets show: a clamped value is not an edit.
        self._gif_resample_saved = self._gif_resample_values()

    def _reset_gif_resample_settings(self) -> None:
        self._show_gif_resample_values({definition.key: definition.default for definition in gif_job.DEFINITIONS})

    def _save_gif_resample_settings(self) -> None:
        """Write only the keys edited here, so a count the Sampler stored meanwhile survives."""
        values = self._gif_resample_values()
        saved = getattr(self, "_gif_resample_saved", {})
        changed = {key: value for key, value in values.items() if saved.get(key) != value}
        if changed:
            service = self._gif_settings()
            for key, value in changed.items():
                service.set(key, value)
        self._gif_resample_saved = values

    def _update_parallel_extraction_resource_estimate(self) -> None:
        enabled = self.enable_queue_check.isChecked()
        self.parallel_extraction_processors_spinbox.setEnabled(enabled)
        workers = self.parallel_extraction_processors_spinbox.value()
        self.resource_simulator_dashboard.update_simulation(
            enabled=enabled,
            workers=workers,
        )

    def _build_mal_section(self) -> QGroupBox:
        mal_groupbox = QGroupBox("MyAnimeList Auto-Fill")
        mal_groupbox.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        mal_layout = QFormLayout(mal_groupbox)
        mal_layout.setContentsMargins(10, 10, 10, 10)

        self.mal_fetch_method_combo = QComboBox()
        for _key, _label in MAL_FETCH_METHODS:
            self.mal_fetch_method_combo.addItem(_label, _key)
        _current_mal_index = self.mal_fetch_method_combo.findData(self.pref_mal_fetch_method)
        self.mal_fetch_method_combo.setCurrentIndex(max(_current_mal_index, 0))
        self.mal_fetch_method_combo.setToolTip(
            "How 'Auto-Fill from MAL' in the Listings tab fetches anime data.\n"
            "Jikan API: default, richest data, but a third-party MAL proxy that\n"
            "  can fail (504) independently of MAL itself for uncached titles.\n"
            "Official MyAnimeList API: hits MAL directly, needs a free client ID\n"
            "  (middleware/config/api_keys.yaml [myanimelist] or MAL_CLIENT_ID),\n"
            "  no character/staff data available.\n"
            "Direct Website Scraping: scrapes myanimelist.net directly, no key\n"
            "  needed, full data, but slower (2-3 page loads) and more fragile."
        )
        mal_layout.addRow("Auto-Fill Method:", self.mal_fetch_method_combo)

        return mal_groupbox

    def _build_slideshow_section(self) -> QGroupBox:
        slideshow_groupbox = QGroupBox("Slideshow Defaults")
        slideshow_groupbox.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        slideshow_def_layout = QFormLayout(slideshow_groupbox)
        slideshow_def_layout.setContentsMargins(10, 10, 10, 10)

        interval_widget = QWidget()
        interval_layout = QHBoxLayout(interval_widget)
        interval_layout.setContentsMargins(0, 0, 0, 0)
        self.slideshow_default_min_spinbox = QSpinBox()
        self.slideshow_default_min_spinbox.setRange(0, 60)
        self.slideshow_default_min_spinbox.setValue(self.pref_slideshow_min)
        self.slideshow_default_min_spinbox.setFixedWidth(60)
        self.slideshow_default_sec_spinbox = QSpinBox()
        self.slideshow_default_sec_spinbox.setRange(0, 59)
        self.slideshow_default_sec_spinbox.setValue(self.pref_slideshow_sec)
        self.slideshow_default_sec_spinbox.setFixedWidth(60)
        interval_layout.addWidget(self.slideshow_default_min_spinbox)
        interval_layout.addWidget(QLabel("min"))
        interval_layout.addWidget(self.slideshow_default_sec_spinbox)
        interval_layout.addWidget(QLabel("sec"))
        interval_layout.addStretch(1)
        slideshow_def_layout.addRow("Default Interval:", interval_widget)

        self.slideshow_default_order_combo = QComboBox()
        self.slideshow_default_order_combo.addItems(["Sequential", "Reverse Sequential", "Random"])
        self.slideshow_default_order_combo.setCurrentText(self.pref_slideshow_order)
        slideshow_def_layout.addRow("Default Playback Order:", self.slideshow_default_order_combo)

        return slideshow_groupbox


__all__ = ["_MiscSectionsMixin"]
