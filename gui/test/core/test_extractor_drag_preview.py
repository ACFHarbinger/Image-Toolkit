from unittest.mock import MagicMock, patch

import pytest

pytestmark = pytest.mark.gui


class TestExtractorTabDragPreview:
    """The main video surface (QMediaPlayer / QGraphicsVideoItem) is never
    touched while the slider is actively being dragged -- a floating
    storyboard-preview popup is updated instead (see storyboard.py). The
    real player frame is only committed once the drag pauses ("settles")
    or releases. This replaces every previous live-decode-during-drag
    approach (subprocess-per-frame, proxy-backed subprocess, persistent
    in-process decoder) -- all of which either couldn't sustain real-time
    cadence under actual interactive dragging or reintroduced QMediaPlayer
    surface-swap bugs. See docs/moon/roadmaps/new_features.md §4.14.

    Every codec (including AV1/VP9) flows through the exact same
    QMediaPlayer path -- native Qt/FFmpeg playback handles them fine, so
    there is no separate transcoded-proxy path to special-case here
    anymore.
    """

    def _make_tab(self, tmp_path):
        from gui.src.tabs.core.extractor_tab import ExtractorTab

        video_path = tmp_path / "episode.mkv"
        video_path.write_text("dummy")

        with (
            patch("gui.src.tabs.core.extractor_tab._media_player.QMediaPlayer"),
            patch("gui.src.tabs.core.extractor_tab._media_player.QAudioOutput"),
        ):
            tab = ExtractorTab()
        mock_player = MagicMock()
        mock_player.position.return_value = 0
        mock_player.duration.return_value = 0
        tab._media_player = mock_player
        tab.video_path = str(video_path)
        tab.duration_ms = 120_000
        tab.slider.setRange(0, 120_000)
        return tab, mock_player, video_path

    def test_drag_tick_never_touches_media_player(self, q_app, tmp_path):
        tab, mock_player, _ = self._make_tab(tmp_path)

        tab._slider_scrubbing = True
        tab._update_drag_preview(45_000)
        tab._update_drag_preview(50_000)
        tab._update_drag_preview(55_000)

        mock_player.setPosition.assert_not_called()
        assert tab.slider.value() == 55_000

    def test_drag_tick_restarts_settle_timer_and_updates_popup(self, q_app, tmp_path):
        from gui.src.helpers.video.storyboard import StoryboardMeta

        tab, _, _ = self._make_tab(tmp_path)
        mock_page = MagicMock()
        mock_page.copy.return_value = MagicMock()
        tab._storyboard_pages = [mock_page]
        tab._storyboard_video_path = tab.video_path
        tab._storyboard_meta = StoryboardMeta(
            interval_ms=2000,
            tile_width=160,
            tile_height=90,
            cols=5,
            tiles_per_page=25,
            count=25,
            duration_ms=120_000,
            pages=["page_0000.jpg"],
        )

        # Patch on tab.video_subtab (the actual owning object), not tab
        # itself: ExtractorTab.__setattr__ forwards writes for attributes
        # that only exist on video_subtab, but mock.patch.object() decides
        # whether to delattr() or restore-the-original on __exit__ based on
        # whether the attribute was in *tab.__dict__* specifically -- it
        # never is here, so patching `tab` directly makes teardown call
        # delattr(tab, "_ensure_scrub_popup"), which fails since the mock
        # was actually stored on video_subtab, not tab.
        with patch.object(tab.video_subtab, "_ensure_scrub_popup") as mock_ensure:
            mock_popup = MagicMock()
            mock_ensure.return_value = mock_popup

            tab._update_drag_preview(4_500)

            mock_popup.show_at.assert_called_once()
            kwargs = mock_popup.show_at.call_args.kwargs
            _, x, y, w, h = tab._storyboard_meta.tile_location_for(4_500)
            assert kwargs["tile_rect"] == (x, y, w, h)
            assert kwargs["pixmap"] is mock_page

        assert tab._drag_settle_timer.isActive()

    def test_settle_commits_real_seek_while_still_dragging(self, q_app, tmp_path):
        tab, mock_player, _ = self._make_tab(tmp_path)
        tab.slider.setValue(30_000)

        with patch.object(tab.slider, "isSliderDown", return_value=True):
            tab._on_drag_settled()

        mock_player.setPosition.assert_called_once_with(30_000)

    def test_settle_is_a_noop_if_already_released(self, q_app, tmp_path):
        tab, mock_player, _ = self._make_tab(tmp_path)

        with patch.object(tab.slider, "isSliderDown", return_value=False):
            tab._on_drag_settled()

        mock_player.setPosition.assert_not_called()

    def test_release_commits_real_seek_and_hides_popup(self, q_app, tmp_path):
        tab, mock_player, _ = self._make_tab(tmp_path)
        tab.slider.setValue(60_000)

        # See test_drag_tick_restarts_settle_timer_and_updates_popup's
        # comment for why this patches tab.video_subtab, not tab.
        with patch.object(tab.video_subtab, "_hide_scrub_popup") as mock_hide:
            tab._slider_scrubbing = True
            tab.set_position_on_release()

            mock_hide.assert_called_once()
        mock_player.setPosition.assert_called_once_with(60_000)
        assert tab._slider_scrubbing is False # pyrefly: ignore [unnecessary-comparison]

    def test_cancel_loading_does_not_wipe_the_storyboard(self, q_app, tmp_path):
        """cancel_loading() is called incidentally by the gallery base class's
        refresh_gallery_view() -- which fires on every search/sort/pagination
        change AND every post-extraction start_loading_gallery(append=True)
        call (snapshot, range/gif/video extraction). None of those are a real
        video switch, so the storyboard scrub-preview data must survive --
        previously cancel_loading() unconditionally called _stop_storyboard(),
        silently breaking the drag-preview popup after every snapshot until
        the user switched videos or restarted the app."""
        from gui.src.helpers.video.storyboard import StoryboardMeta

        tab, _, _ = self._make_tab(tmp_path)
        mock_page = MagicMock()
        tab._storyboard_pages = [mock_page]
        tab._storyboard_video_path = tab.video_path
        tab._storyboard_meta = StoryboardMeta(
            interval_ms=2000,
            tile_width=160,
            tile_height=90,
            cols=5,
            tiles_per_page=25,
            count=25,
            duration_ms=120_000,
            pages=["page_0000.jpg"],
        )

        tab.cancel_loading()

        assert tab._storyboard_pages == [mock_page]
        assert tab._storyboard_meta is not None


class TestStoryboardBelongsToOpenVideo:
    """A storyboard result must only be shown for the video it was built
    from: a build cancelled by a video switch can still deliver a queued
    result (episode 01 showed episode 02's frames, 2026-11-17)."""

    @staticmethod
    def _cache(monkeypatch, tmp_path, *names):
        from PIL import Image

        import gui.src.helpers.video.storyboard as sb

        monkeypatch.setattr(sb, "_STORYBOARD_DIR", tmp_path / "boards")
        vids = []
        for i, name in enumerate(names):
            vid = tmp_path / name
            vid.write_text(name)
            meta_path = sb.storyboard_meta_path_for(str(vid))
            meta_path.parent.mkdir(parents=True)
            Image.new("RGB", (160, 90), (40 * i, 0, 0)).save(meta_path.parent / "page_0000.jpg")
            meta_path.write_text(sb.StoryboardMeta(1000, 160, 90, 1, 1, 1, 1000, ["page_0000.jpg"]).to_json())
            vids.append((str(vid), str(meta_path)))
        return vids

    def test_late_result_for_previous_video_is_ignored(self, q_app, tmp_path, monkeypatch):
        from gui.src.tabs.core.extractor_tab import VideoExtractorSubTab

        (ep1, meta1), (ep2, meta2) = self._cache(monkeypatch, tmp_path, "ep01.mkv", "ep02.mkv")
        tab = VideoExtractorSubTab()
        tab.video_path = ep1
        tab._on_storyboard_ready(meta1)
        assert tab._storyboard_video_path == ep1
        tab._on_storyboard_ready(meta2)  # queued from the cancelled ep02 build
        assert tab._storyboard_video_path == ep1
        assert len(tab._storyboard_pages) == 1
        tab.close()

    def test_stale_builder_cannot_touch_the_current_build(self, q_app, tmp_path, monkeypatch):
        from gui.src.tabs.core.extractor_tab import VideoExtractorSubTab

        ((ep1, _),) = self._cache(monkeypatch, tmp_path, "ep01.mkv")
        tab = VideoExtractorSubTab()
        tab.video_path = ep1
        current, stale = MagicMock(), MagicMock()
        tab._storyboard_builder = current
        tab._on_builder_failed(stale, RuntimeError("cancelled"))
        tab._on_builder_finished(stale, None)
        assert tab._storyboard_builder is current
        tab._storyboard_builder = None
        tab.close()

    def test_preview_hidden_when_pages_belong_to_another_video(self, q_app, tmp_path, monkeypatch):
        from gui.src.tabs.core.extractor_tab import VideoExtractorSubTab

        (ep1, meta1), (ep2, _) = self._cache(monkeypatch, tmp_path, "ep01.mkv", "ep02.mkv")
        tab = VideoExtractorSubTab()
        tab.video_path = ep1
        tab._on_storyboard_ready(meta1)
        tab.video_path = ep2  # switched; ep02's storyboard not ready yet
        tab._update_drag_preview(500)
        assert tab._scrub_popup is None  # never built for the wrong video
        tab.close()
