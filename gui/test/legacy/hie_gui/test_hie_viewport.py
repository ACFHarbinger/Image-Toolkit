"""HieViewport keyboard zoom and themed status text."""

from PIL import Image
from PySide6 import QtTest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from viewport import HieViewport

from gui.src.theming.theme_api import color


def _loaded_viewport(tmp_path):
    path = tmp_path / "canvas.png"
    Image.new("RGB", (64, 48), color="red").save(path)
    viewport = HieViewport()
    assert viewport.load_image(str(path))
    return viewport


def test_ctrl_plus_minus_zoom_and_ctrl_zero_fits(q_app, tmp_path):
    viewport = _loaded_viewport(tmp_path)
    fitted = viewport.transform().m11()

    QtTest.QTest.keyClick(viewport, Qt.Key.Key_Equal, Qt.KeyboardModifier.ControlModifier)
    assert viewport.transform().m11() > fitted
    QtTest.QTest.keyClick(viewport, Qt.Key.Key_Minus, Qt.KeyboardModifier.ControlModifier)
    QtTest.QTest.keyClick(viewport, Qt.Key.Key_Minus, Qt.KeyboardModifier.ControlModifier)
    assert viewport.transform().m11() < fitted
    QtTest.QTest.keyClick(viewport, Qt.Key.Key_0, Qt.KeyboardModifier.ControlModifier)
    assert viewport.transform().m11() == fitted


def test_viewport_takes_keyboard_focus(q_app):
    assert HieViewport().focusPolicy() & Qt.FocusPolicy.TabFocus


def test_status_text_uses_the_theme_accent(q_app):
    viewport = HieViewport()
    viewport.show_status("hello")
    (text,) = viewport.scene().items()
    assert text.defaultTextColor() == QColor(color("accent"))
