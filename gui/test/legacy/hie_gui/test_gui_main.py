"""Standalone HIE runner (main.py)."""

import os
import subprocess
import sys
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


def test_hie_gui_just_recipe_runs_the_package_module():
    recipe = (REPO_ROOT / "tools" / "gui" / "justfile").read_text(encoding="utf-8")
    assert "python -m gui.src.legacy.hie_gui.main {{ARGS}}" in recipe


def test_runner_resolves_as_a_package_module():
    # Mirror the just recipe: cwd is the repo root and nothing else is on the path.
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    result = subprocess.run(
        [sys.executable, "-m", "gui.src.legacy.hie_gui.main", "--help"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        env={**env, "QT_QPA_PLATFORM": "offscreen", "CUDA_VISIBLE_DEVICES": ""},
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "usage: hie-gui" in result.stdout
