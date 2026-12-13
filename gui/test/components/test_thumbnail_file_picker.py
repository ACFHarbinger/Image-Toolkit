from gui.src.components.dialogs.thumbnail_file_picker import ThumbnailFilePicker
from PySide6.QtGui import QColor, QImage


def test_thumbnail_file_picker_initialization(q_app, tmp_path):
    # Create test image files
    img1 = tmp_path / "test1.png"
    img2 = tmp_path / "test2.jpg"
    txt = tmp_path / "note.txt"

    # Save a small valid PNG
    image = QImage(64, 64, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))
    image.save(str(img1))
    image.save(str(img2))
    txt.write_text("not an image")

    dialog = ThumbnailFilePicker(
        caption="Test Picker",
        start_dir=str(tmp_path),
        single_selection=True,
    )

    assert dialog.windowTitle() == "Test Picker"
    assert dialog._current_dir == str(tmp_path)
    assert len(dialog._item_map) == 2
    assert str(img1) in dialog._item_map
    assert str(img2) in dialog._item_map
    assert str(txt) not in dialog._item_map

    dialog.close()


def test_thumbnail_file_picker_selection(q_app, tmp_path):
    img1 = tmp_path / "photo.png"
    image = QImage(32, 32, QImage.Format.Format_RGB32)
    image.fill(QColor("blue"))
    image.save(str(img1))

    dialog = ThumbnailFilePicker(
        start_dir=str(tmp_path),
        single_selection=True,
    )

    # Select item in grid
    item = dialog._item_map[str(img1)]
    item.setSelected(True)
    dialog._update_status()

    assert "photo.png" in dialog._status_label.text()
    dialog._accept()
    assert dialog.selected_path() == str(img1)

    dialog.close()


def _images(tmp_path, n, stem):
    image = QImage(32, 32, QImage.Format.Format_RGB32)
    image.fill(QColor("green"))
    for i in range(n):
        image.save(str(tmp_path / f"{stem}_{i:03d}.png"))


def test_first_click_does_not_reflow_the_grid(q_app, tmp_path):
    """A long selected filename used to widen the dialog through the status
    label, reflowing the grid so another image sat under the cursor."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    _images(tmp_path, 30, "Akane wa Tsumare Somerareru - 01 [1080p-HEVC][hstream.moe]_smart")
    dialog = ThumbnailFilePicker(start_dir=str(tmp_path), single_selection=True)
    dialog.show()
    q_app.processEvents()
    grid = dialog._grid
    item = grid.item(7)
    rect, width = grid.visualItemRect(item), dialog.width()
    QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, rect.center())
    q_app.processEvents()
    assert grid.selectedItems() == [item]
    assert dialog.width() == width
    assert grid.visualItemRect(item) == rect
    assert item.text() in dialog._status_label.full_text()
    dialog.close()


def test_file_items_reserve_thumbnail_space_before_loading(q_app, tmp_path):
    _images(tmp_path, 3, "img")
    dialog = ThumbnailFilePicker(start_dir=str(tmp_path))
    assert all(not it.icon().isNull() for it in dialog._item_map.values())
    dialog.close()
