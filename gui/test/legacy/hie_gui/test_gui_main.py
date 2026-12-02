"""Standalone HIE runner (main.py)."""

import os
import subprocess
import sys
import tomllib
from importlib import import_module
from pathlib import Path

from PIL import Image
from PySide6.QtWidgets import QMainWindow

from gui.src.legacy.hie_gui.main import HieTab, build_parser, create_window

REPO_ROOT = Path(__file__).resolve().parents[4]


def test_build_parser():
    parser = build_parser()
    args = parser.parse_args(["--image", "sample.png"])
    assert args.image == "sample.png"


def test_create_window(q_app):
    window = create_window()
    assert isinstance(window, QMainWindow)
    assert window.windowTitle() == "Hybrid Image Editor"
    assert isinstance(window.centralWidget(), HieTab)


def test_create_window_opens_the_image(q_app, tmp_path):
    path = tmp_path / "start.png"
    Image.new("RGB", (8, 8)).save(path)
    window = create_window(image=str(path))
    assert window.centralWidget().session.document.metadata["source"] == str(path)


def test_create_window_reports_an_unreadable_image(q_app, tmp_path, capsys):
    create_window(image=str(tmp_path / "missing.png"))
    assert "could not open image" in capsys.readouterr().err


def test_hie_gui_console_script_targets_main():
    project = tomllib.loads((REPO_ROOT / "gui" / "pyproject.toml").read_text(encoding="utf-8"))
    module_name, _, attr = project["project"]["scripts"]["hie-gui"].partition(":")
    assert getattr(import_module(module_name), attr) is import_module("gui.src.legacy.hie_gui.main").main


def test_runner_resolves_as_a_package_module():
    result = subprocess.run(
        [sys.executable, "-m", "gui.src.legacy.hie_gui.main", "--help"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "CUDA_VISIBLE_DEVICES": "", "PYTHONPATH": str(REPO_ROOT)},
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "usage: hie-gui" in result.stdout
