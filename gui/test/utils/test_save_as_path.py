"""Unit tests for Save As default-path helper used by output-config filename fields."""

from gui.src.utils.save_as_path import suggested_save_as_path


class TestSuggestedSaveAsPath:
    def test_empty_filename_is_blank_without_directories(self):
        assert suggested_save_as_path("") == ""
        assert suggested_save_as_path("   ") == ""
        assert suggested_save_as_path("", extension=".png") == ""

    def test_empty_filename_returns_output_directory_only(self, tmp_path):
        assert suggested_save_as_path("", output_dir=str(tmp_path)) == str(tmp_path)
        assert suggested_save_as_path("  ", extension=".png", output_dir=str(tmp_path)) == str(tmp_path)

    def test_empty_filename_falls_back_to_fallback_directory(self, tmp_path):
        fallback = tmp_path / "fallback"
        fallback.mkdir()
        assert suggested_save_as_path("", fallback_dir=str(fallback)) == str(fallback)

    def test_appends_format_extension_when_filename_has_none(self, tmp_path):
        got = suggested_save_as_path("merged_image", extension=".png", output_dir=str(tmp_path))
        assert got == str(tmp_path / "merged_image.png")

    def test_accepts_extension_without_a_leading_dot(self, tmp_path):
        got = suggested_save_as_path("merged_image", extension="png", output_dir=str(tmp_path))
        assert got == str(tmp_path / "merged_image.png")

    def test_does_not_double_an_existing_extension(self, tmp_path):
        got = suggested_save_as_path("merged_image.PNG", extension=".png", output_dir=str(tmp_path))
        assert got == str(tmp_path / "merged_image.PNG")

    def test_appends_format_extension_when_user_extension_differs(self, tmp_path):
        # Matches Merge "Save" path construction in _merge_execution.start_merge.
        got = suggested_save_as_path("shot.jpg", extension=".png", output_dir=str(tmp_path))
        assert got == str(tmp_path / "shot.jpg.png")

    def test_prefers_configured_output_directory_over_fallback(self, tmp_path):
        output_dir = tmp_path / "out"
        fallback = tmp_path / "fallback"
        output_dir.mkdir()
        fallback.mkdir()
        got = suggested_save_as_path(
            "shot",
            extension=".png",
            output_dir=str(output_dir),
            fallback_dir=str(fallback),
        )
        assert got == str(output_dir / "shot.png")

    def test_uses_fallback_when_output_directory_is_missing(self, tmp_path):
        fallback = tmp_path / "fallback"
        fallback.mkdir()
        got = suggested_save_as_path(
            "shot",
            extension=".gif",
            output_dir=str(tmp_path / "missing"),
            fallback_dir=str(fallback),
        )
        assert got == str(fallback / "shot.gif")

    def test_filename_only_when_no_directory_is_available(self):
        assert suggested_save_as_path("shot", extension=".png") == "shot.png"

    def test_strips_directory_components_from_the_filename_field(self, tmp_path):
        got = suggested_save_as_path("../escape.png", extension=".png", output_dir=str(tmp_path))
        assert got == str(tmp_path / "escape.png")
