"""Regression tests for finished-payload thread cleanup and safe disconnect."""

from __future__ import annotations

import warnings

from gui.src.utils.qt_signal import on_thread_finished, safe_disconnect


class _FakeThread:
    def __init__(self) -> None:
        self.deleted = False

    def deleteLater(self) -> None:
        self.deleted = True


def test_finished_payload_does_not_replace_the_thread():
    thread = _FakeThread()
    discarded: list[object] = []
    slot = on_thread_finished(thread, discard=discarded.append)

    # This is the payload MergeWorker.finished emits after a stitch.
    slot("/tmp/frr3s6hf.png")

    assert thread.deleted
    assert discarded == [thread]


def test_cleanup_is_a_no_op_for_a_non_thread_object():
    discarded: list[object] = []
    slot = on_thread_finished("/tmp/frr3s6hf.png", discard=discarded.append)
    slot("/tmp/frr3s6hf.png")
    assert discarded == ["/tmp/frr3s6hf.png"]


def test_safe_disconnect_of_a_missing_slot_does_not_warn(q_app):
    from PySide6.QtCore import QObject, Signal

    class Source(QObject):
        finished = Signal(object)

        def slot(self, *_payload: object) -> None:
            return None

    source = Source()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        safe_disconnect(source.finished, source.slot)
        assert not any(issubclass(w.category, RuntimeWarning) for w in caught)


def test_safe_disconnect_removes_a_connected_slot(q_app):
    from PySide6.QtCore import QObject, Signal

    class Source(QObject):
        finished = Signal(object)

    received: list[object] = []
    source = Source()
    source.finished.connect(received.append)
    assert safe_disconnect(source.finished, received.append) is True
    source.finished.emit("path")
    assert received == []
