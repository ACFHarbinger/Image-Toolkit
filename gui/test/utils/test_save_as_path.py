"""Unit tests for Save As default-path helper used by output-config filename fields."""

from pathlib import Path

from gui.src.utils.save_as_path import next_available_counter_path, suggested_save_as_path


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


def _touch(directory: Path, *names: str) -> None:
    for name in names:
        (directory / name).write_bytes(b"")


class TestNextAvailableCounterPath:
    def test_first_file_is_one_when_none_exist(self, tmp_path):
        got = next_available_counter_path(str(tmp_path), "panorama.png", extension=".png")
        assert got == str(tmp_path / "panorama1.png")

    def test_uses_next_integer_after_a_contiguous_run(self, tmp_path):
        _touch(tmp_path, *[f"panorama{i}.png" for i in range(1, 13)])
        got = next_available_counter_path(str(tmp_path), "panorama.png", extension=".png")
        assert got == str(tmp_path / "panorama13.png")

    def test_fills_the_lowest_gap(self, tmp_path):
        _touch(tmp_path, *[f"panorama{i}.png" for i in list(range(1, 6)) + list(range(7, 13))])
        got = next_available_counter_path(str(tmp_path), "panorama.png", extension=".png")
        assert got == str(tmp_path / "panorama6.png")

    def test_ignores_files_with_a_different_extension(self, tmp_path):
        _touch(tmp_path, "panorama1.jpg", "panorama2.jpg", "panorama1.png")
        got = next_available_counter_path(str(tmp_path), "panorama.png", extension=".png")
        assert got == str(tmp_path / "panorama2.png")

    def test_ignores_the_unnumbered_base_filename(self, tmp_path):
        _touch(tmp_path, "panorama.png", "panorama1.png")
        got = next_available_counter_path(str(tmp_path), "panorama.png", extension=".png")
        assert got == str(tmp_path / "panorama2.png")

    def test_leading_zeros_occupy_the_parsed_integer(self, tmp_path):
        _touch(tmp_path, "panorama03.png", "panorama1.png", "panorama2.png")
        got = next_available_counter_path(str(tmp_path), "panorama.png", extension=".png")
        assert got == str(tmp_path / "panorama4.png")

    def test_leading_zero_only_leaves_one_free(self, tmp_path):
        _touch(tmp_path, "panorama03.png")
        got = next_available_counter_path(str(tmp_path), "panorama.png", extension=".png")
        assert got == str(tmp_path / "panorama1.png")

    def test_zero_is_not_a_positive_taken_slot(self, tmp_path):
        _touch(tmp_path, "panorama0.png", "panorama00.png")
        got = next_available_counter_path(str(tmp_path), "panorama.png", extension=".png")
        assert got == str(tmp_path / "panorama1.png")

    def test_typed_panorama2_is_not_kept_as_the_prefix(self, tmp_path):
        # Typed "panorama2.png" must use stem "panorama", not append X onto
        # "panorama2" (panorama21, panorama22, …).
        _touch(tmp_path, "panorama2.png", "panorama21.png")
        got = next_available_counter_path(str(tmp_path), "panorama2.png", extension=".png")
        assert got == str(tmp_path / "panorama1.png")

    def test_short_digit_suffix_is_stripped_in_an_empty_directory(self, tmp_path):
        got = next_available_counter_path(str(tmp_path), "v2.png", extension=".png")
        assert got == str(tmp_path / "v1.png")

    def test_missing_directory_starts_at_one(self, tmp_path):
        missing = tmp_path / "missing"
        got = next_available_counter_path(str(missing), "panorama.png", extension=".png")
        assert got == str(missing / "panorama1.png")

    def test_no_directory_returns_the_counted_filename_only(self):
        assert next_available_counter_path("", "panorama.png", extension=".png") == "panorama1.png"
        assert next_available_counter_path(None, "panorama", extension=".png") == "panorama1.png"

    def test_empty_filename_returns_the_directory_only(self, tmp_path):
        assert next_available_counter_path(str(tmp_path), "") == str(tmp_path)
        assert next_available_counter_path("", "  ") == ""

    def test_unreadable_directory_starts_at_one(self, tmp_path, monkeypatch):
        def boom(_path):
            raise OSError("permission denied")

        monkeypatch.setattr("gui.src.utils.save_as_path.os.listdir", boom)
        got = next_available_counter_path(str(tmp_path), "panorama.png", extension=".png")
        assert got == str(tmp_path / "panorama1.png")

    def test_appends_extension_when_the_filename_has_none(self, tmp_path):
        _touch(tmp_path, "panorama1.png")
        got = next_available_counter_path(str(tmp_path), "panorama", extension=".png")
        assert got == str(tmp_path / "panorama2.png")

    def test_case_sensitive_platforms_do_not_count_a_different_case(self, tmp_path, monkeypatch):
        monkeypatch.setattr("gui.src.utils.save_as_path.os.path.normcase", lambda s: s)
        _touch(tmp_path, "Panorama1.png")
        got = next_available_counter_path(str(tmp_path), "panorama.png", extension=".png")
        assert got == str(tmp_path / "panorama1.png")

    def test_case_insensitive_platforms_count_a_folded_name(self, tmp_path, monkeypatch):
        monkeypatch.setattr("gui.src.utils.save_as_path.os.path.normcase", lambda s: s.lower())
        _touch(tmp_path, "Panorama1.PNG")
        got = next_available_counter_path(str(tmp_path), "panorama.png", extension=".png")
        assert got == str(tmp_path / "panorama2.png")

    def test_suggested_save_as_path_applies_the_counter_when_asked(self, tmp_path):
        _touch(tmp_path, "merged_image1.png", "merged_image2.png")
        got = suggested_save_as_path("merged_image", extension=".png", output_dir=str(tmp_path), use_counter=True)
        assert got == str(tmp_path / "merged_image3.png")

    def test_suggested_save_as_path_counter_keeps_blank_name_when_filename_is_empty(self, tmp_path):
        _touch(tmp_path, "merged_image1.png")
        got = suggested_save_as_path("", extension=".png", output_dir=str(tmp_path), use_counter=True)
        assert got == str(tmp_path)

    def test_peels_a_prefilled_counter_so_nineteen_becomes_twenty(self, tmp_path):
        # Bug: field still held "panorama1" (Save As prefill / persisted name),
        # so panorama11–19 were read as counters 1–9 and the next name was
        # panorama110.
        _touch(tmp_path, *[f"panorama{i}.png" for i in range(1, 20)])
        for field in (
            "panorama",
            "panorama1",
            "panorama1.png",
            "panorama2",
            "panorama2.png",
            "panorama19",
            "panorama19.png",
        ):
            got = next_available_counter_path(str(tmp_path), field, extension=".png")
            assert got == str(tmp_path / "panorama20.png"), field

    def test_peels_a_prefilled_counter_so_ninety_nine_becomes_one_hundred(self, tmp_path):
        _touch(tmp_path, *[f"panorama{i}.png" for i in range(1, 100)])
        for field in ("panorama", "panorama1", "panorama99", "panorama99.png"):
            got = next_available_counter_path(str(tmp_path), field, extension=".png")
            assert got == str(tmp_path / "panorama100.png"), field

    def test_prefilled_name_still_fills_a_gap(self, tmp_path):
        _touch(tmp_path, *[f"panorama{i}.png" for i in list(range(1, 6)) + list(range(7, 13))])
        got = next_available_counter_path(str(tmp_path), "panorama12.png", extension=".png")
        assert got == str(tmp_path / "panorama6.png")

    def test_digit_ending_base_is_kept_when_no_prefix1_series_exists(self, tmp_path):
        # "img2024" is a literal stem (a year), not "img" plus counter 2024,
        # unless img1 already started an "img" series.
        _touch(tmp_path, "img2024.png", "img20241.png")
        got = next_available_counter_path(str(tmp_path), "img2024.png", extension=".png")
        assert got == str(tmp_path / "img20242.png")

    def test_digit_ending_base_starts_at_one_in_an_empty_directory(self, tmp_path):
        got = next_available_counter_path(str(tmp_path), "img2024.png", extension=".png")
        assert got == str(tmp_path / "img20241.png")

    def test_digit_ending_base_peels_when_a_prefix1_series_exists(self, tmp_path):
        _touch(tmp_path, "img1.png", "img2.png", "img2024.png")
        got = next_available_counter_path(str(tmp_path), "img2024.png", extension=".png")
        assert got == str(tmp_path / "img3.png")

    def test_suggested_save_as_path_peels_a_prefilled_counter(self, tmp_path):
        _touch(tmp_path, *[f"merged_image{i}.png" for i in range(1, 20)])
        got = suggested_save_as_path(
            "merged_image19",
            extension=".png",
            output_dir=str(tmp_path),
            use_counter=True,
        )
        assert got == str(tmp_path / "merged_image20.png")

    def test_empty_dir_keeps_a_name_that_is_already_the_next_counter(self, tmp_path):
        # Bug: the tab shows panorama1.png (field prefilled / resolved name)
        # but a second pass treated "panorama1" as the base and wrote panorama11.png.
        for field in ("panorama1", "panorama1.png"):
            got = next_available_counter_path(str(tmp_path), field, extension=".png")
            assert got == str(tmp_path / "panorama1.png"), field

    def test_empty_dir_still_appends_one_to_a_non_numbered_name(self, tmp_path):
        got = next_available_counter_path(str(tmp_path), "panorama", extension=".png")
        assert got == str(tmp_path / "panorama1.png")

    def test_existing_series_from_a_numbered_or_plain_field_uses_the_next_free(self, tmp_path):
        _touch(tmp_path, "panorama1.png", "panorama2.png")
        for field in ("panorama", "panorama1", "panorama2", "panorama2.png"):
            got = next_available_counter_path(str(tmp_path), field, extension=".png")
            assert got == str(tmp_path / "panorama3.png"), field

    def test_suggested_save_as_path_does_not_double_append_in_an_empty_dir(self, tmp_path):
        got = suggested_save_as_path(
            "panorama1",
            extension=".png",
            output_dir=str(tmp_path),
            use_counter=True,
        )
        assert got == str(tmp_path / "panorama1.png")

    def test_series_without_file_one_does_not_turn_nineteen_into_110_or_191(self, tmp_path):
        # Leftover of the empty-dir double-append: the tab showed panorama1..19
        # but the disk has panorama11..19 and no panorama1.png. Requiring
        # prefix1.ext to peel left the field "panorama1" as the base (next 10
        # → panorama110) or "panorama19" as a literal stem (→ panorama191).
        # Match ^panorama(\d+)\.png$; lowest unused N is 1.
        _touch(tmp_path, *[f"panorama{i}.png" for i in range(11, 20)])
        for field in ("panorama", "panorama1", "panorama19", "panorama19.png"):
            written = next_available_counter_path(str(tmp_path), field, extension=".png")
            displayed = suggested_save_as_path(field, extension=".png", output_dir=str(tmp_path), use_counter=True)
            assert written == str(tmp_path / "panorama1.png"), field
            assert displayed == written, field

    def test_displayed_name_equals_written_name_from_one_through_twenty(self, tmp_path):
        # The tab may feed the last shown/written name back as the next prefix.
        field = "panorama1"
        for n in range(1, 21):
            written = next_available_counter_path(str(tmp_path), field, extension=".png")
            displayed = suggested_save_as_path(field, extension=".png", output_dir=str(tmp_path), use_counter=True)
            assert displayed == written
            assert Path(written).name == f"panorama{n}.png"
            Path(written).write_bytes(b"")
            field = Path(written).name

    def test_nine_becomes_ten_and_ninety_nine_becomes_one_hundred(self, tmp_path):
        _touch(tmp_path, *[f"panorama{i}.png" for i in range(1, 10)])
        for field in ("panorama", "panorama9", "panorama9.png"):
            written = next_available_counter_path(str(tmp_path), field, extension=".png")
            displayed = suggested_save_as_path(field, extension=".png", output_dir=str(tmp_path), use_counter=True)
            assert written == str(tmp_path / "panorama10.png"), field
            assert displayed == written, field

        _touch(tmp_path, *[f"panorama{i}.png" for i in range(10, 100)])
        for field in ("panorama", "panorama99", "panorama99.png"):
            written = next_available_counter_path(str(tmp_path), field, extension=".png")
            displayed = suggested_save_as_path(field, extension=".png", output_dir=str(tmp_path), use_counter=True)
            assert written == str(tmp_path / "panorama100.png"), field
            assert displayed == written, field

    def test_akane_stitch_series_and_literal_digit_underscore_stem(self, tmp_path):
        _touch(tmp_path, *[f"Akane_stitch{i}.png" for i in range(1, 20)])
        for field in ("Akane_stitch", "Akane_stitch19", "Akane_stitch19.png"):
            written = next_available_counter_path(str(tmp_path), field, extension=".png")
            displayed = suggested_save_as_path(field, extension=".png", output_dir=str(tmp_path), use_counter=True)
            assert written == str(tmp_path / "Akane_stitch20.png"), field
            assert displayed == written, field

        # "img2024_" is a literal base (underscore after the year), not a peel.
        got = next_available_counter_path(str(tmp_path), "img2024_", extension=".png")
        assert got == str(tmp_path / "img2024_1.png")
        assert suggested_save_as_path("img2024_", extension=".png", output_dir=str(tmp_path), use_counter=True) == got

    def test_numbered_field_still_fills_the_lowest_gap(self, tmp_path):
        _touch(tmp_path, *[f"panorama{i}.png" for i in list(range(1, 6)) + list(range(7, 13))])
        for field in ("panorama", "panorama5", "panorama12", "panorama12.png"):
            written = next_available_counter_path(str(tmp_path), field, extension=".png")
            displayed = suggested_save_as_path(field, extension=".png", output_dir=str(tmp_path), use_counter=True)
            assert written == str(tmp_path / "panorama6.png"), field
            assert displayed == written, field

    def test_typed_panoramaY_png_strips_Y_and_uses_lowest_unused(self, tmp_path):
        # Owner: typing panorama1.png / panorama2.png / panorama19.png must
        # strip Y and use stem "panorama". Keeping Y in the prefix produced
        # panorama1+10=panorama110 and panorama2+X=panorama2X.
        _touch(tmp_path, *[f"panorama{i}.png" for i in range(1, 20)])
        for field in ("panorama1.png", "panorama2.png", "panorama19.png"):
            written = next_available_counter_path(str(tmp_path), field, extension=".png")
            displayed = suggested_save_as_path(field, extension=".png", output_dir=str(tmp_path), use_counter=True)
            assert written == str(tmp_path / "panorama20.png"), field
            assert displayed == written, field

    def test_typed_panorama2_png_in_empty_dir_is_not_panorama21(self, tmp_path):
        for field in ("panorama2", "panorama2.png"):
            written = next_available_counter_path(str(tmp_path), field, extension=".png")
            displayed = suggested_save_as_path(field, extension=".png", output_dir=str(tmp_path), use_counter=True)
            assert written == str(tmp_path / "panorama1.png"), field
            assert displayed == written, field
