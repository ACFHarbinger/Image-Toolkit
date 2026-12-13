"""HieTab / HieEditorTab: proposals, restoration jobs, keyboard and a11y."""

import threading
import time

import pytest

# `hie_tab` is the alias gui.src.legacy installs; the app's tab factory
# resolves HieEditorTab through it.
from hie_tab import HieEditorTab, HieTab
from middleware.src.hie.jobs import JobProgress, JobResult, JobStatus
from middleware.src.hie.models import ModelUnavailable
from middleware.src.hie.pipeline import ProposalPipeline
from middleware.src.hie.policies import Policy, PolicyProposal, PolicySpec
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication

from gui.src.theming.theme_api import color


def _wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met before timeout")
        QApplication.processEvents()
        time.sleep(0.005)


def _image(tmp_path, name="canvas.png", size=(32, 24)):
    path = tmp_path / name
    Image.new("RGB", size, color="blue").save(path)
    return str(path)


class _Policy(Policy):
    spec = PolicySpec("double", "0", "test", "obs.v1", "act.v1")

    def __init__(self, *, refuse_feedback=False):
        self.threads = []
        self.feedback_calls = []
        self.refuse_feedback = refuse_feedback

    def propose(self, observation):
        self.threads.append(threading.current_thread())
        return PolicyProposal("p-1", "localized_tone", {"strength": 0.1, "radius": 24.0}, 0.75)

    def feedback(self, proposal_id, reward):
        if self.refuse_feedback:
            raise ValueError("feedback refused")
        self.feedback_calls.append((proposal_id, reward))


def _tab_with_policy(**policy_kwargs):
    policy = _Policy(**policy_kwargs)
    pipeline = ProposalPipeline()
    pipeline.register_policy("double", policy)
    return HieTab(pipeline), policy


def _preview(tab):
    tab.preview_button.click()
    _wait_until(lambda: tab.preview_button.isEnabled())


class _FakeHandle:
    job_id = "job-1"

    def __init__(self):
        self.samples = []
        self.cancelled = False
        self._result = None

    @property
    def done(self):
        return self._result is not None

    def drain_progress(self):
        drained, self.samples = self.samples, []
        return drained

    def cancel(self):
        self.cancelled = True

    def result(self, timeout=None):
        return self._result

    def finish(self, result):
        self._result = result


class _FakeRestoration:
    def __init__(self, operations=None, error=None):
        self.operations = operations or {"deblur": ["pillow"], "masked_inpainting": ["pillow"]}
        self.error = error
        self.calls = []
        self.handle = _FakeHandle()

    def capabilities(self):
        return self.operations

    def submit(self, operation, input_ref, *, backend, options):
        if self.error is not None:
            raise self.error
        self.calls.append((operation, input_ref, backend, options))
        return self.handle


def _tab_with_restoration(tmp_path, **kwargs):
    restoration = _FakeRestoration(**kwargs)
    tab = HieTab(restoration=restoration)
    assert tab.load_image_path(_image(tmp_path))
    return tab, restoration


def _select(tab, label):
    tab.restoration_select.setCurrentText(label)
    assert tab.restoration_select.currentText() == label


# ─── Restored from submodules/HIE/gui/test (bd5935c70^) ─────────────────────


def test_hie_tab_initialization(q_app):
    tab = HieTab()
    assert tab.open_image_button.text() == "Open Image…"
    assert tab.tool_select.count() > 0
    assert tab.restoration_select.count() > 0
    assert tab.session is not None


def test_hie_editor_tab_is_embeddable_alias(q_app):
    tab = HieEditorTab()
    assert isinstance(tab, HieTab)
    assert tab.open_image_button.text() == "Open Image…"


def test_hie_tab_load_image_path(q_app, tmp_path):
    img_path = _image(tmp_path, "test_canvas.png", (100, 100))

    tab = HieTab()
    success = tab.load_image_path(img_path)

    assert success is True
    assert tab._history is not None
    assert tab._history.current.sequence.frames[0].source == img_path
    assert tab.session.document.metadata["source"] == img_path


def test_tab_factory_path_resolves_to_this_tab(q_app):
    import gui.src.tabs

    assert gui.src.tabs.HieEditorTab is HieEditorTab


# ─── Proposals: preview, accept, reject ──────────────────────────────────────


def test_reject_button_follows_the_pending_proposal(q_app):
    tab, policy = _tab_with_policy()
    assert not tab.accept_button.isEnabled()
    assert not tab.reject_button.isEnabled()

    _preview(tab)
    assert tab.accept_button.isEnabled()
    assert tab.reject_button.isEnabled()
    details = tab.proposal_details_label.text()
    assert "Action: localized_tone" in details
    assert "Parameters: strength=0.1, radius=24" in details
    assert "Confidence: 0.75" in details

    document = tab.session.document
    tab.reject_button.click()
    assert not tab.accept_button.isEnabled()
    assert not tab.reject_button.isEnabled()
    assert tab._last_proposal is None
    assert tab.proposal_details_label.text() == "No proposal pending"
    assert tab.session.document is document
    assert [record.name for record in tab.session.rejected_proposals] == ["double"]
    assert policy.feedback_calls == [("p-1", -1.0)]
    assert "rejected" in tab.operation_status_label.text()


def test_accept_records_history_and_sends_positive_feedback(q_app):
    tab, policy = _tab_with_policy()
    _preview(tab)
    tab.accept_button.click()
    assert tab.session.document.metadata["accepted_proposals"]
    assert policy.feedback_calls == [("p-1", 1.0)]
    assert not tab.reject_button.isEnabled()


def test_preview_runs_off_the_gui_thread(q_app):
    tab, policy = _tab_with_policy()
    _preview(tab)
    assert policy.threads and policy.threads[0] is not threading.main_thread()


def test_preview_of_unregistered_tool_reports_instead_of_raising(q_app):
    tab, _policy = _tab_with_policy()
    tab.tool_select.addItem("ghost")
    tab.tool_select.setCurrentText("ghost")
    _preview(tab)
    assert "Preview failed" in tab.operation_status_label.text()
    assert "ghost" in tab.operation_status_label.text()
    assert not tab.accept_button.isEnabled()


def test_preview_for_a_replaced_document_is_discarded(q_app, tmp_path):
    tab, _policy = _tab_with_policy()
    tab.preview_button.click()
    tab.load_image_path(_image(tmp_path))
    _wait_until(lambda: tab.preview_button.isEnabled())
    assert tab._last_proposal is None
    assert not tab.accept_button.isEnabled()


def test_refused_feedback_keeps_the_proposal_pending(q_app):
    tab, _policy = _tab_with_policy(refuse_feedback=True)
    _preview(tab)
    tab.accept_button.click()
    assert "Could not accept proposal: feedback refused" in tab.operation_status_label.text()
    assert "accepted_proposals" not in tab.session.document.metadata
    assert tab.accept_button.isEnabled()


# ─── Restoration: recoverable failures ───────────────────────────────────────


def test_masked_inpainting_without_mask_or_permission_does_not_raise(q_app, tmp_path):
    tab = HieTab()
    assert tab.load_image_path(_image(tmp_path))
    _select(tab, "masked_inpainting / pillow")

    tab.queue_restoration_preview()
    assert "Choose a mask" in tab.operation_status_label.text()
    assert tab._job is None

    tab.set_mask_path(_image(tmp_path, "mask.png"))
    tab.queue_restoration_preview()
    assert "Confirm you own" in tab.operation_status_label.text()
    assert tab._job is None


def test_masked_inpainting_passes_mask_and_permission(q_app, tmp_path):
    tab, restoration = _tab_with_restoration(tmp_path)
    _select(tab, "masked_inpainting / pillow")
    mask = _image(tmp_path, "mask.png")
    tab.set_mask_path(mask)
    tab.permission_checkbox.setChecked(True)
    tab.queue_restoration_preview()
    assert restoration.calls[0][3] == {"mask_ref": mask, "permission_confirmed": True}


def test_mask_controls_are_enabled_only_for_masked_inpainting(q_app, tmp_path):
    tab, _restoration = _tab_with_restoration(tmp_path)
    _select(tab, "deblur / pillow")
    assert not tab.mask_button.isEnabled()
    assert not tab.permission_checkbox.isEnabled()
    _select(tab, "masked_inpainting / pillow")
    assert tab.mask_button.isEnabled()
    assert tab.permission_checkbox.isEnabled()


def test_new_document_clears_mask_and_permission(q_app, tmp_path):
    tab, _restoration = _tab_with_restoration(tmp_path)
    tab.set_mask_path(_image(tmp_path, "mask.png"))
    tab.permission_checkbox.setChecked(True)
    tab.load_image_path(_image(tmp_path, "other.png"))
    assert tab._mask_path is None
    assert not tab.permission_checkbox.isChecked()


@pytest.mark.parametrize(
    "error",
    [ModelUnavailable("no runtime"), ValueError("bad option"), PermissionError("not yours")],
)
def test_submit_errors_are_reported(q_app, tmp_path, error):
    tab, _restoration = _tab_with_restoration(tmp_path, error=error)
    _select(tab, "deblur / pillow")
    tab.queue_restoration_preview()
    assert f"Could not start deblur: {error}" == tab.operation_status_label.text()
    assert tab.restoration_button.isEnabled()


# ─── Restoration: job lifecycle ──────────────────────────────────────────────


def test_job_progress_updates_bar_and_cancel_reaches_the_handle(q_app, tmp_path):
    tab, restoration = _tab_with_restoration(tmp_path)
    _select(tab, "deblur / pillow")
    tab.queue_restoration_preview()
    handle = restoration.handle
    assert tab._job_timer.isActive()
    assert tab.cancel_button.isEnabled()
    assert not tab.restoration_button.isEnabled()

    handle.samples.append(JobProgress(0.4, "applying CPU deblur baseline"))
    tab._poll_restoration_job()
    assert tab.restoration_progress.value() == 40
    assert "applying CPU deblur baseline" in tab.operation_status_label.text()

    tab.cancel_button.click()
    assert handle.cancelled
    handle.finish(JobResult(JobStatus.CANCELLED))
    tab._poll_restoration_job()
    assert tab.operation_status_label.text() == "deblur (pillow) cancelled"
    assert tab.restoration_progress.value() == 0
    assert not tab._job_timer.isActive()
    assert not tab.cancel_button.isEnabled()
    assert tab.restoration_button.isEnabled()


def test_failed_job_reports_its_error(q_app, tmp_path):
    tab, restoration = _tab_with_restoration(tmp_path)
    _select(tab, "deblur / pillow")
    tab.queue_restoration_preview()
    restoration.handle.finish(JobResult(JobStatus.FAILED, error="image does not exist"))
    tab._poll_restoration_job()
    assert tab.operation_status_label.text() == "deblur (pillow) failed: image does not exist"


def test_completed_job_previews_output_and_keeps_the_document(q_app, tmp_path):
    source = _image(tmp_path)
    tab = HieTab()
    assert tab.load_image_path(source)
    _select(tab, "deblur / pillow")
    tab.restoration_button.click()
    _wait_until(lambda: tab._job is None)

    output = tmp_path / "canvas.deblur.png"
    assert output.is_file()
    assert "preview: canvas.deblur.png (original unchanged)" in tab.operation_status_label.text()
    assert tab.restoration_progress.value() == 100
    assert tab.session.document.metadata["source"] == source
    assert tab.viewport._pixmap_item is not None
    assert tab.show_original_button.isEnabled()

    tab.show_original_button.click()
    assert not tab.show_original_button.isEnabled()
    assert tab.operation_status_label.text() == "Showing the original document"


def test_close_cancels_the_running_job(q_app, tmp_path):
    tab, restoration = _tab_with_restoration(tmp_path)
    _select(tab, "deblur / pillow")
    tab.queue_restoration_preview()
    tab.close()
    assert restoration.handle.cancelled
    assert not tab._job_timer.isActive()


def test_new_document_cancels_the_running_job(q_app, tmp_path):
    tab, restoration = _tab_with_restoration(tmp_path)
    _select(tab, "deblur / pillow")
    tab.queue_restoration_preview()
    tab.load_image_path(_image(tmp_path, "other.png"))
    assert restoration.handle.cancelled
    assert tab._job is None


# ─── Keyboard and accessibility ──────────────────────────────────────────────


def test_controls_have_accessible_names_and_descriptions(q_app):
    tab = HieTab()
    widgets = [
        tab.open_image_button,
        tab.tool_select,
        tab.preview_button,
        tab.accept_button,
        tab.reject_button,
        tab.proposal_details_label,
        tab.restoration_select,
        tab.mask_button,
        tab.permission_checkbox,
        tab.restoration_button,
        tab.cancel_button,
        tab.restoration_progress,
        tab.show_original_button,
        tab.viewport,
        tab.document_status_label,
        tab.operation_status_label,
    ]
    for widget in widgets:
        assert widget.accessibleName(), widget
        assert widget.accessibleDescription(), widget


def test_shortcuts_are_tab_scoped_with_the_documented_keys(q_app):
    tab = HieTab()
    expected = {
        tab.open_action: "Ctrl+O",
        tab.preview_action: "Ctrl+P",
        tab.accept_action: "Ctrl+Return",
        tab.reject_action: "Ctrl+Backspace",
        tab.queue_action: "Ctrl+R",
        tab.cancel_action: "Esc",
    }
    for action, key in expected.items():
        assert action.shortcut() == QKeySequence(key)
        assert action.shortcutContext() == Qt.ShortcutContext.WidgetWithChildrenShortcut
        assert action in tab.actions()
    assert QKeySequence("Ctrl+Enter") in tab.accept_action.shortcuts()


def test_shortcut_actions_drive_preview_accept_and_reject(q_app):
    tab, policy = _tab_with_policy()
    tab.preview_action.trigger()
    _wait_until(lambda: tab.preview_button.isEnabled())
    assert tab._last_proposal is not None
    tab.reject_action.trigger()
    assert policy.feedback_calls == [("p-1", -1.0)]

    tab.preview_action.trigger()
    _wait_until(lambda: tab.preview_button.isEnabled())
    tab.accept_action.trigger()
    assert policy.feedback_calls[-1] == ("p-1", 1.0)

    # Disabled buttons keep their shortcuts inert.
    tab.accept_action.trigger()
    assert len(policy.feedback_calls) == 2


def test_queue_and_cancel_shortcuts_drive_the_job(q_app, tmp_path):
    tab, restoration = _tab_with_restoration(tmp_path)
    _select(tab, "deblur / pillow")
    tab.queue_action.trigger()
    assert restoration.calls
    tab.cancel_action.trigger()
    assert restoration.handle.cancelled


def test_open_shortcut_opens_the_file_dialog(q_app, tmp_path, monkeypatch):
    import hie_tab

    path = _image(tmp_path)
    monkeypatch.setattr(hie_tab.QFileDialog, "getOpenFileName", lambda *a, **k: (path, ""))
    tab = HieTab()
    tab.open_action.trigger()
    assert tab.session.document.metadata["source"] == path


def test_tab_order_follows_the_workflow(q_app):
    tab = HieTab()
    chain = [
        tab.open_image_button,
        tab.tool_select,
        tab.preview_button,
        tab.accept_button,
        tab.reject_button,
        tab.restoration_select,
        tab.mask_button,
        tab.permission_checkbox,
        tab.restoration_button,
        tab.cancel_button,
        tab.show_original_button,
        tab.viewport,
    ]
    # Non-focusable widgets sit between them in the raw chain; Tab skips those.
    seen = []
    widget = chain[0]
    while len(seen) < len(chain):
        if widget.focusPolicy() & Qt.FocusPolicy.TabFocus and widget in chain:
            seen.append(widget)
        widget = widget.nextInFocusChain()
    assert [w.accessibleName() for w in seen] == [w.accessibleName() for w in chain]


def test_status_labels_use_theme_tokens(q_app):
    tab = HieTab()
    assert "#8a97a6" not in tab.document_status_label.styleSheet()
    assert "#8ed8df" not in tab.operation_status_label.styleSheet()
    assert color("muted_text") in tab.document_status_label.styleSheet()
    assert color("accent") in tab.operation_status_label.styleSheet()


def test_real_key_presses_reach_the_tab_shortcuts(q_app):
    from PySide6.QtTest import QTest

    tab, policy = _tab_with_policy()
    tab.show()
    tab.activateWindow()
    assert QTest.qWaitForWindowActive(tab, 2000)
    tab.tool_select.setFocus()

    QTest.keyClick(tab.tool_select, Qt.Key.Key_P, Qt.KeyboardModifier.ControlModifier)
    _wait_until(lambda: tab._last_proposal is not None)
    QTest.keyClick(tab.tool_select, Qt.Key.Key_Backspace, Qt.KeyboardModifier.ControlModifier)
    assert policy.feedback_calls == [("p-1", -1.0)]
