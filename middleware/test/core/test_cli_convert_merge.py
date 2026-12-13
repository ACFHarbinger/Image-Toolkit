"""CLI convert/merge: documented flags, exit codes, synthetic-image edits."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from middleware.controllers.backend_dispatch import dispatch_core
from middleware.controllers.cli.arg_parser import parse_params

backend = pytest.importorskip("backend")


def _rgb(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (8, 8)) -> Path:
    Image.new("RGB", size, color).save(path)
    return path


class TestDocumentedConvertCli:
    def test_top_level_convert_aliases_core_convert(self):
        argv = [
            "prog",
            "convert",
            "--output_format",
            "png",
            "--input_path",
            "input.webp",
            "--output_path",
            "out.png",
            "--input_formats",
            "webp",
            "avif",
        ]
        with patch.object(sys, "argv", argv):
            cmd, args = parse_params()
        assert cmd == "core"
        assert args["core_command"] == "convert"
        assert args["input"] == ["input.webp"]
        assert args["format"] == "png"
        assert args["output"] == "out.png"
        assert args["input_formats"] == ["webp", "avif"]

    def test_core_convert_accepts_documented_flag_aliases(self):
        argv = [
            "prog",
            "core",
            "convert",
            "--input_path",
            "a.jpg",
            "--output_format",
            "jpeg",
        ]
        with patch.object(sys, "argv", argv):
            cmd, args = parse_params()
        assert cmd == "core"
        assert args["core_command"] == "convert"
        assert args["input"] == ["a.jpg"]
        assert args["format"] == "jpeg"


class TestConvertDispatch:
    def test_single_file_png_to_jpeg(self, tmp_path):
        src = _rgb(tmp_path / "src.png", (12, 34, 56))
        out = tmp_path / "dst.jpeg"
        dispatch_core(
            {
                "core_command": "convert",
                "input": [str(src)],
                "output": str(out),
                "format": "jpeg",
            }
        )
        assert out.exists()
        with Image.open(out) as img:
            assert img.format == "JPEG"
            assert img.size == (8, 8)

    def test_batch_directory_filters_input_formats(self, tmp_path):
        src_dir = tmp_path / "in"
        src_dir.mkdir()
        _rgb(src_dir / "keep.jpg", (1, 2, 3))
        _rgb(src_dir / "skip.png", (4, 5, 6))
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        dispatch_core(
            {
                "core_command": "convert",
                "input": [str(src_dir)],
                "output": str(out_dir),
                "format": "png",
                "input_formats": ["jpg"],
            }
        )
        converted = list(out_dir.glob("*"))
        assert [p.name for p in converted] == ["keep.png"]

    def test_recursive_converts_nested_directory(self, tmp_path):
        nested = tmp_path / "in" / "sub"
        nested.mkdir(parents=True)
        _rgb(nested / "deep.jpg", (9, 9, 9))
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        dispatch_core(
            {
                "core_command": "convert",
                "input": [str(tmp_path / "in")],
                "output": str(out_dir),
                "format": "png",
                "input_formats": ["jpg"],
                "recursive": True,
            }
        )
        assert (out_dir / "deep.png").exists()

    def test_missing_input_exits_nonzero(self, tmp_path):
        missing = tmp_path / "nope.png"
        with pytest.raises(SystemExit) as exited:
            dispatch_core(
                {
                    "core_command": "convert",
                    "input": [str(missing)],
                    "output": str(tmp_path / "out.png"),
                    "format": "png",
                }
            )
        assert exited.value.code == 1


class TestMergeDispatch:
    def test_horizontal_merge_of_synthetic_images(self, tmp_path):
        left = _rgb(tmp_path / "left.png", (255, 0, 0), (4, 4))
        right = _rgb(tmp_path / "right.png", (0, 0, 255), (4, 4))
        out = tmp_path / "merged.png"
        dispatch_core(
            {
                "core_command": "merge",
                "input": [str(left), str(right)],
                "output": str(out),
                "direction": "horizontal",
                "spacing": 0,
            }
        )
        assert out.exists()
        with Image.open(out) as img:
            assert img.size == (8, 4)

    def test_merge_missing_file_exits_nonzero(self, tmp_path):
        only = _rgb(tmp_path / "only.png", (0, 0, 0))
        with pytest.raises(SystemExit) as exited:
            dispatch_core(
                {
                    "core_command": "merge",
                    "input": [str(only), str(tmp_path / "missing.png")],
                    "output": str(tmp_path / "out.png"),
                    "direction": "horizontal",
                }
            )
        assert exited.value.code == 1
