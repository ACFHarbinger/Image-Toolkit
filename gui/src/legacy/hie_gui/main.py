"""Standalone HIE PySide6 application entry point.

Run from the repo root with ``python -m gui.src.legacy.hie_gui.main [--image PATH]``,
or ``just hie-gui``. There is no console script: the editable install does
not put ``gui`` on sys.path.
"""

from __future__ import annotations

import argparse
import sys

from PySide6.QtWidgets import QApplication, QMainWindow

from gui.src.legacy.hie_gui.hie_tab import HieTab


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hie-gui", description="Standalone Hybrid Image Editor")
    parser.add_argument("--image", help="open this image file on startup")
    return parser


def create_window(*, image: str | None = None) -> QMainWindow:
    window = QMainWindow()
    window.setWindowTitle("Hybrid Image Editor")
    tab = HieTab()
    window.setCentralWidget(tab)
    window.resize(1100, 720)
    # load_image_path needs no mapped window, so it can run before show().
    if image and not tab.load_image_path(image):
        print(f"hie-gui: could not open image: {image}", file=sys.stderr)
    return window


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    window = create_window(image=args.image)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
