"""Snapshot opens the frame picker at the watch position (2026-11-10)."""

from unittest.mock import MagicMock

import pytest
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import QDialog

import gui.src.tabs.core.extractor_tab._extraction_execution as ex
from gui.src.tabs.core.extractor_tab import VideoExtractorSubTab

pytestmark = pytest.mark.gui


@pytest.fixture
def picker(monkeypatch):
    seen = {}

    def _dlg(path, start_ms, parent):
        seen["start_ms"] = start_ms
        d = MagicMock()
        d.exec.return_value = QDialog.DialogCode.Rejected
        return d

    monkeypatch.setattr(ex, "FrameSelectionDialog", _dlg)
    return seen


def _player(pos, state=QMediaPlayer.PlaybackState.PausedState):
    p = MagicMock()
    p.position.return_value = pos
    p.playbackState.return_value = state
    return p


def test_snapshot_uses_player_position_without_a_start(q_app, picker):
    tab = VideoExtractorSubTab()
    tab.video_path = "/tmp/ep.mp4"
    tab.start_time_ms = 0
    tab._media_player = _player(83_250, QMediaPlayer.PlaybackState.PlayingState)
    tab.extract_single_frame()
    assert picker["start_ms"] == 83_250
    tab._media_player.pause.assert_called_once()
    tab.close()


def test_snapshot_ignores_the_range_start(q_app, picker):
    tab = VideoExtractorSubTab()
    tab.video_path = "/tmp/ep.mp4"
    tab.start_time_ms = 5_000
    tab._media_player = _player(42_000)
    tab.extract_single_frame()
    assert picker["start_ms"] == 42_000
    tab.close()


def test_restored_session_uses_the_pending_position(q_app, picker):
    tab = VideoExtractorSubTab()
    tab.video_path = "/tmp/ep.mp4"
    tab._media_player = None
    tab._pending_media_position = 7_500
    tab.extract_single_frame()
    assert picker["start_ms"] == 7_500
    tab.close()


def test_setting_a_range_keeps_the_snapshot_label(q_app):
    tab = VideoExtractorSubTab()
    tab.start_time_ms, tab.end_time_ms = 1_000, 2_000
    tab._update_range_labels()
    assert tab.btn_snapshot.text() == "📸 Snapshot Frame"
    tab.close()
