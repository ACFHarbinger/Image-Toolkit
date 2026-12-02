"""Embeddable HIE editor tab backed by the shared middleware contracts.

Also exports `HieEditorTab`, an alias of `HieTab` used by host tab
registries (Image-Toolkit desktop, settings relaunch lists, etc.) — see
the alias definition at the bottom of this file for why it's a plain
alias rather than a separate subclass.
"""

from __future__ import annotations

import os
from itertools import pairwise
from typing import Any

# Engine package moved to middleware.src.hie (#1037). This Qt tab stays here.
from middleware.src.hie.document import Document, FrameSequence
from middleware.src.hie.jobs import JobStatus
from middleware.src.hie.models import ModelUnavailable
from middleware.src.hie.pipeline import (
    PipelineProposal,
    PipelineSession,
    PipelineUnavailable,
    ProposalPipeline,
    RestorationPipeline,
    build_default_pipeline,
)
from PySide6.QtCore import Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from viewport import HieViewport

from gui.src.helpers.base import BaseQRunnableWorker
from gui.src.theming.theme_api import ThemeColor, qss

IMAGE_FILE_FILTER = "Images (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff *.exr);;All files (*)"
NO_TOOLS_LABEL = "No assistance tools registered"
NO_RESTORATION_LABEL = "No restoration backends"
MASKED_INPAINTING = "masked_inpainting"
JOB_POLL_INTERVAL_MS = 100

# Failures a user can fix from the tab (bad input, missing mask/permission,
# unregistered tool, absent optional backend) — reported, never raised.
RECOVERABLE_ERRORS = (ValueError, PermissionError, PipelineUnavailable, ModelUnavailable)

SHORTCUTS = {
    "open": "Ctrl+O",
    "preview": "Ctrl+P",
    "accept": "Ctrl+Return",
    "reject": "Ctrl+Backspace",
    "queue": "Ctrl+R",
    "cancel": "Esc",
}


class _PolicyPreviewWorker(BaseQRunnableWorker):
    """Build a policy proposal off the GUI thread (policies may run inference)."""

    def __init__(self, session: PipelineSession, name: str, observation: dict[str, Any]) -> None:
        super().__init__()
        self._session = session
        self._name = name
        self._observation = observation

    def _execute(self) -> object:
        return self._session.preview_policy(self._name, self._observation)


def describe_proposal(proposal: PipelineProposal) -> str:
    """Human-readable action, parameters and confidence of a pending proposal."""
    payload = proposal.to_dict()["proposal"]
    action = payload.get("action") or payload.get("operation") or proposal.name
    parameters = payload.get("parameters") or payload.get("payload") or {}
    if parameters:
        params_text = ", ".join(f"{key}={_format_value(value)}" for key, value in parameters.items())
    else:
        params_text = "none"
    confidence = float(payload.get("confidence") or 0.0)
    return f"Action: {action}\nParameters: {params_text}\nConfidence: {confidence:.2f}"


def _format_value(value: Any) -> str:
    return f"{value:g}" if isinstance(value, float) else str(value)


class HieTab(QWidget):
    """Hybrid layer/node editing surface suitable for Image-Toolkit tabs."""

    status_changed = Signal(str)
    document_opened = Signal(str)

    def __init__(
        self,
        pipeline: ProposalPipeline | None = None,
        *,
        restoration: RestorationPipeline | None = None,
        session: PipelineSession | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        if session is not None:
            self.session = session
        else:
            untitled = Document(
                "untitled",
                FrameSequence.still(""),
                metadata={"source": "standalone"},
            )
            self.session = PipelineSession(
                untitled,
                pipeline=pipeline if pipeline is not None else build_default_pipeline(),
                restoration=restoration,
            )
        self._last_proposal: PipelineProposal | None = None
        self._preview_worker: _PolicyPreviewWorker | None = None
        self._preview_session: PipelineSession | None = None
        self._job = None
        self._job_label = ""
        self._has_restoration_paths = False
        self._mask_path: str | None = None

        # ─── Toolbar: document actions ──────────────────────────────────────
        title_label = QLabel("Hybrid Image Editor")
        title_label.setStyleSheet("font-size: 15px; font-weight: 600;")
        self.open_image_button = QPushButton("Open Image…")
        self.open_image_button.setToolTip(f"Load a still image as a new HIE document ({SHORTCUTS['open']})")
        self.open_image_button.clicked.connect(self.open_image)

        toolbar = QHBoxLayout()
        toolbar.addWidget(title_label)
        toolbar.addStretch()
        toolbar.addWidget(self.open_image_button)

        self.document_status_label = QLabel("No document loaded")
        self.document_status_label.setStyleSheet(qss("status_color_dynamic", STATUS_COLOR=ThemeColor("muted_text")))
        self.operation_status_label = QLabel("")
        self.operation_status_label.setStyleSheet(qss("status_color_dynamic", STATUS_COLOR=ThemeColor("accent")))

        status_row = QHBoxLayout()
        status_row.addWidget(self.document_status_label)
        status_row.addStretch()
        status_row.addWidget(self.operation_status_label)

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setFrameShadow(QFrame.Shadow.Sunken)

        # ─── Canvas ──────────────────────────────────────────────────────────
        self.viewport = HieViewport()
        self.viewport.show_status("Open an image or video sequence to begin")

        # ─── Sidebar: assistance controls, grouped ──────────────────────────
        self.tool_select = QComboBox()
        self.tool_select.addItems([NO_TOOLS_LABEL])
        self.preview_button = QPushButton("Preview assistance")
        self.preview_button.setToolTip(f"Ask the selected tool for a proposal ({SHORTCUTS['preview']})")
        self.accept_button = QPushButton("Accept proposal")
        self.accept_button.setToolTip(f"Record the proposal in document history ({SHORTCUTS['accept']})")
        self.reject_button = QPushButton("Reject proposal")
        self.reject_button.setToolTip(f"Discard the proposal and tell the tool ({SHORTCUTS['reject']})")
        self.accept_button.setEnabled(False)
        self.reject_button.setEnabled(False)
        self.preview_button.clicked.connect(self.preview_assistance)
        self.accept_button.clicked.connect(self.accept_proposal)
        self.reject_button.clicked.connect(self.reject_proposal)
        self.proposal_details_label = QLabel()
        self.proposal_details_label.setWordWrap(True)
        self.proposal_details_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        tool_label = QLabel("&Tool")
        tool_label.setBuddy(self.tool_select)
        decision_row = QHBoxLayout()
        decision_row.addWidget(self.accept_button)
        decision_row.addWidget(self.reject_button)

        assistance_group = QGroupBox("HIE Assistance")
        assistance_layout = QVBoxLayout(assistance_group)
        assistance_layout.addWidget(tool_label)
        assistance_layout.addWidget(self.tool_select)
        assistance_layout.addWidget(self.preview_button)
        assistance_layout.addWidget(self.proposal_details_label)
        assistance_layout.addLayout(decision_row)

        self.restoration_select = QComboBox()
        self.restoration_select.addItems([NO_RESTORATION_LABEL])
        self.restoration_select.currentTextChanged.connect(self._update_restoration_inputs)
        self.mask_button = QPushButton("Choose mask…")
        self.mask_button.setToolTip("Image whose non-black pixels mark the area to inpaint")
        self.mask_button.clicked.connect(self.choose_mask)
        self.mask_label = QLabel()
        self.permission_checkbox = QCheckBox("I own this image or have permission to edit it")
        self.restoration_button = QPushButton("Queue restoration preview")
        self.restoration_button.setToolTip(f"Run the restoration as a cancellable preview ({SHORTCUTS['queue']})")
        self.restoration_button.clicked.connect(self.queue_restoration_preview)
        self.cancel_button = QPushButton("Cancel job")
        self.cancel_button.setToolTip(f"Cancel the running restoration ({SHORTCUTS['cancel']})")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_restoration)
        self.show_original_button = QPushButton("Show original")
        self.show_original_button.setToolTip("Return the canvas to the open document")
        self.show_original_button.setEnabled(False)
        self.show_original_button.clicked.connect(self.show_original)
        self.restoration_progress = QProgressBar()
        self.restoration_progress.setRange(0, 100)
        self.restoration_progress.setValue(0)

        restoration_label = QLabel("Operation / &backend")
        restoration_label.setBuddy(self.restoration_select)
        job_row = QHBoxLayout()
        job_row.addWidget(self.restoration_button)
        job_row.addWidget(self.cancel_button)

        restoration_group = QGroupBox("Restoration")
        restoration_layout = QVBoxLayout(restoration_group)
        restoration_layout.addWidget(restoration_label)
        restoration_layout.addWidget(self.restoration_select)
        restoration_layout.addWidget(self.mask_button)
        restoration_layout.addWidget(self.mask_label)
        restoration_layout.addWidget(self.permission_checkbox)
        restoration_layout.addLayout(job_row)
        restoration_layout.addWidget(self.restoration_progress)
        restoration_layout.addWidget(self.show_original_button)

        sidebar = QWidget()
        sidebar.setMinimumWidth(220)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(0, 0, 0, 0)
        sidebar_layout.addWidget(assistance_group)
        sidebar_layout.addWidget(restoration_group)
        sidebar_layout.addStretch()

        splitter = QSplitter()
        splitter.addWidget(self.viewport)
        splitter.addWidget(sidebar)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setSizes([760, 240])

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)
        layout.addLayout(toolbar)
        layout.addLayout(status_row)
        layout.addWidget(divider)
        layout.addWidget(splitter)

        self._job_timer = QTimer(self)
        self._job_timer.setInterval(JOB_POLL_INTERVAL_MS)
        self._job_timer.timeout.connect(self._poll_restoration_job)

        self._install_shortcuts()
        self._set_accessibility()
        self._set_tab_order()
        self._show_proposal(None)
        self.set_mask_path(None)
        self.refresh_capabilities()

    @property
    def pipeline(self) -> ProposalPipeline:
        return self.session.pipeline

    @property
    def _history(self):
        """Compatibility alias used by existing GUI tests and host hooks."""
        return self.session.history

    # ─── Keyboard & accessibility ───────────────────────────────────────────
    def _install_shortcuts(self) -> None:
        self.open_action = self._add_shortcut("open", self.open_image_button)
        self.preview_action = self._add_shortcut("preview", self.preview_button)
        self.accept_action = self._add_shortcut("accept", self.accept_button)
        self.reject_action = self._add_shortcut("reject", self.reject_button)
        self.queue_action = self._add_shortcut("queue", self.restoration_button)
        self.cancel_action = self._add_shortcut("cancel", self.cancel_button)
        self.accept_action.setShortcuts([QKeySequence(SHORTCUTS["accept"]), QKeySequence("Ctrl+Enter")])

    def _add_shortcut(self, key: str, button: QPushButton) -> QAction:
        action = QAction(button.text(), self)
        action.setShortcut(QKeySequence(SHORTCUTS[key]))
        # Tab-scoped so other tabs keep these keys; routed through the button
        # so a disabled button leaves its shortcut inert.
        action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        action.triggered.connect(button.click)
        self.addAction(action)
        return action

    def _set_accessibility(self) -> None:
        described = (
            (self.open_image_button, "Open image", "Choose an image file to edit."),
            (self.tool_select, "Assistance tool", "Tool asked for an editing proposal."),
            (self.preview_button, "Preview assistance", "Generate a proposal without changing the document."),
            (self.proposal_details_label, "Pending proposal", "Action, parameters and confidence of the proposal."),
            (self.accept_button, "Accept proposal", "Add the pending proposal to the undoable document history."),
            (self.reject_button, "Reject proposal", "Discard the pending proposal; the document is unchanged."),
            (self.restoration_select, "Restoration operation and backend", "Restoration to run as a preview."),
            (self.mask_button, "Choose inpainting mask", "Masked inpainting needs a mask the size of the image."),
            (self.mask_label, "Selected mask", "Path of the inpainting mask."),
            (self.permission_checkbox, "Edit permission", "Confirm you own the image or may edit it."),
            (self.restoration_button, "Queue restoration preview", "Start a cancellable restoration preview."),
            (self.cancel_button, "Cancel restoration job", "Stop the running restoration preview."),
            (self.restoration_progress, "Restoration progress", "Progress of the running restoration preview."),
            (self.show_original_button, "Show original", "Show the open document instead of the preview."),
            (self.viewport, "Image canvas", "Ctrl+Plus and Ctrl+Minus zoom, Ctrl+0 fits the image."),
            (self.document_status_label, "Document", "Name of the open document."),
            (self.operation_status_label, "Status", "Result of the last editor operation."),
        )
        for widget, name, description in described:
            widget.setAccessibleName(name)
            widget.setAccessibleDescription(description)

    def _set_tab_order(self) -> None:
        chain = (
            self.open_image_button,
            self.tool_select,
            self.preview_button,
            self.accept_button,
            self.reject_button,
            self.restoration_select,
            self.mask_button,
            self.permission_checkbox,
            self.restoration_button,
            self.cancel_button,
            self.show_original_button,
            self.viewport,
        )
        for first, second in pairwise(chain):
            QWidget.setTabOrder(first, second)

    # ─── Documents ──────────────────────────────────────────────────────────
    def open_image(self) -> None:
        """Prompt for an image file and load it as a new HIE document."""
        path, _selected_filter = QFileDialog.getOpenFileName(self, "Open Image", "", IMAGE_FILE_FILTER)
        if not path:
            return
        self.load_image_path(path)

    def load_image_path(self, path: str) -> bool:
        """Load `path` into the viewport and start a fresh document history for it.

        Returns whether the image loaded successfully — callers (e.g. a host
        application opening a file from elsewhere) can check this without
        going through the file dialog in `open_image`.
        """
        if not self.viewport.load_image(path):
            self._set_status(f"Failed to open image: {path}")
            return False

        document = Document(
            os.path.basename(path) or path,
            FrameSequence.still(path),
            metadata={"source": path},
        )
        self.session = PipelineSession(
            document,
            pipeline=self.session.pipeline,
            restoration=self.session.restoration,
        )
        self._reset_for_new_document()
        self.document_status_label.setText(os.path.basename(path))
        self.document_status_label.setToolTip(path)
        self._set_status(f"Opened {os.path.basename(path)}")
        self.document_opened.emit(path)
        return True

    def set_history(self, history) -> None:
        """Attach host-supplied document history while keeping the same pipelines."""
        self.session = PipelineSession(
            history.current,
            pipeline=self.session.pipeline,
            restoration=self.session.restoration,
        )
        # Preserve undo stack by swapping history after construction.
        self.session.history = history
        self._reset_for_new_document()

    def _reset_for_new_document(self) -> None:
        # A job, proposal, mask or permission belongs to the previous document.
        self._stop_restoration_job(cancel=True)
        self._show_proposal(None)
        self.set_mask_path(None)
        self.permission_checkbox.setChecked(False)
        self.restoration_progress.setValue(0)
        self.show_original_button.setEnabled(False)

    def refresh_capabilities(self) -> None:
        capabilities = self.session.pipeline.capabilities()
        self.tool_select.clear()
        policies = capabilities["policies"]
        self.tool_select.addItems(policies or [NO_TOOLS_LABEL])

        restoration = self.session.restoration.capabilities()
        self.restoration_select.clear()
        labels: list[str] = []
        for operation, backends in restoration.items():
            for backend in backends:
                labels.append(f"{operation} / {backend}")
        self.restoration_select.addItems(labels or [NO_RESTORATION_LABEL])
        self._has_restoration_paths = bool(labels)
        self.restoration_button.setEnabled(self._has_restoration_paths and self._job is None)
        self._update_restoration_inputs()

        self.status_changed.emit(
            f"{len(capabilities['models'])} models · {len(policies)} policies · {len(labels)} restoration paths"
        )

    # ─── Assistance proposals ───────────────────────────────────────────────
    def preview_assistance(self) -> None:
        name = self.tool_select.currentText()
        if not name or name == NO_TOOLS_LABEL:
            self._set_status("Register a policy before requesting assistance")
            return
        if self._preview_worker is not None:
            self._set_status("A preview is already being generated")
            return
        self._show_proposal(None)
        worker = _PolicyPreviewWorker(self.session, name, {"source": "hie-gui"})
        worker.signals.finished.connect(self._on_preview_finished)
        worker.signals.error.connect(self._on_preview_failed)
        self._preview_worker = worker
        self._preview_session = self.session
        self.preview_button.setEnabled(False)
        self._set_status(f"Generating {name} proposal…")
        QThreadPool.globalInstance().start(worker)

    def _on_preview_failed(self, exc: object) -> None:
        if self._preview_session is self.session:
            self._set_status(f"Preview failed: {exc}")

    def _on_preview_finished(self, proposal: object) -> None:
        current = self._preview_session is self.session
        self._preview_worker = None
        self._preview_session = None
        self.preview_button.setEnabled(True)
        # None: the error slot already reported it. Stale: a newer document
        # replaced the session the proposal was built for.
        if proposal is None or not current:
            return
        self._show_proposal(proposal)
        self._set_status(f"Preview ready: {proposal.proposal.action} (accept or reject)")

    def accept_proposal(self) -> None:
        if self._last_proposal is None:
            self._set_status("Preview a proposal before accepting")
            return
        try:
            self.session.accept(self._last_proposal)
        except RECOVERABLE_ERRORS as exc:
            self._set_status(f"Could not accept proposal: {exc}")
            return
        self._show_proposal(None)
        self._set_status("Proposal accepted and added to document history")

    def reject_proposal(self) -> None:
        if self._last_proposal is None:
            self._set_status("Preview a proposal before rejecting")
            return
        try:
            self.session.reject(self._last_proposal)
        except RECOVERABLE_ERRORS as exc:
            self._set_status(f"Could not reject proposal: {exc}")
            return
        self._show_proposal(None)
        self._set_status("Proposal rejected; document unchanged")

    def _show_proposal(self, proposal: PipelineProposal | None) -> None:
        self._last_proposal = proposal
        pending = proposal is not None
        self.accept_button.setEnabled(pending)
        self.reject_button.setEnabled(pending)
        text = describe_proposal(proposal) if pending else "No proposal pending"
        self.proposal_details_label.setText(text)

    # ─── Restoration jobs ───────────────────────────────────────────────────
    def choose_mask(self) -> None:
        path, _selected_filter = QFileDialog.getOpenFileName(self, "Choose Inpainting Mask", "", IMAGE_FILE_FILTER)
        if path:
            self.set_mask_path(path)

    def set_mask_path(self, path: str | None) -> None:
        self._mask_path = path or None
        self.mask_label.setText(os.path.basename(path) if path else "No mask selected")
        self.mask_label.setToolTip(path or "")

    def _update_restoration_inputs(self, *_args) -> None:
        masked = self.restoration_select.currentText().startswith(f"{MASKED_INPAINTING} /")
        for widget in (self.mask_button, self.mask_label, self.permission_checkbox):
            widget.setEnabled(masked)

    def queue_restoration_preview(self) -> None:
        """Submit a cancellable restoration job for the active document source."""
        label = self.restoration_select.currentText()
        if label == NO_RESTORATION_LABEL or " / " not in label:
            self._set_status("No restoration backend selected")
            return
        if self._job is not None:
            self._set_status("A restoration job is already running")
            return
        operation, backend = label.split(" / ", 1)
        source = self.session.document.metadata.get("source") or ""
        if not source or source == "standalone":
            self._set_status("Open an image before queuing restoration")
            return
        options: dict[str, Any] = {}
        if operation == MASKED_INPAINTING:
            if not self._mask_path:
                self._set_status("Choose a mask image before masked inpainting")
                return
            if not self.permission_checkbox.isChecked():
                self._set_status("Confirm you own or may edit this image before masked inpainting")
                return
            options = {"mask_ref": self._mask_path, "permission_confirmed": True}
        try:
            handle = self.session.submit_restoration(operation, source, backend=backend, options=options)
        except RECOVERABLE_ERRORS as exc:
            self._set_status(f"Could not start {operation}: {exc}")
            return
        self._job = handle
        self._job_label = f"{operation} ({backend})"
        self.restoration_progress.setValue(0)
        self.restoration_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self._job_timer.start()
        self._set_status(f"Queued {self._job_label} job {handle.job_id} (Esc cancels)")

    def cancel_restoration(self) -> None:
        if self._job is None or self._job.done:
            return
        self._job.cancel()
        self.cancel_button.setEnabled(False)
        self._set_status(f"Cancelling {self._job_label}…")

    def _poll_restoration_job(self) -> None:
        handle = self._job
        if handle is None:
            self._job_timer.stop()
            return
        # Read `done` before draining: every sample reported before completion
        # is then guaranteed to be in this drain.
        done = handle.done
        for sample in handle.drain_progress():
            self.restoration_progress.setValue(round(min(max(sample.fraction, 0.0), 1.0) * 100))
            if sample.message:
                self._set_status(f"{self._job_label}: {sample.message}")
        if done:
            self._finish_restoration_job(handle.result(0))

    def _finish_restoration_job(self, result) -> None:
        label = self._job_label
        self._stop_restoration_job(cancel=False)
        if result.ok:
            self.restoration_progress.setValue(100)
            output_ref = getattr(result.value, "output_ref", None)
            # The preview only replaces what the canvas shows; the document
            # (and its source path) stays the original.
            if output_ref and self.viewport.load_image(output_ref):
                self._set_status(f"{label} preview: {os.path.basename(output_ref)} (original unchanged)")
            else:
                self._set_status(f"{label} finished but its preview could not be loaded: {output_ref}")
            self.show_original_button.setEnabled(True)
        elif result.status is JobStatus.CANCELLED:
            self.restoration_progress.setValue(0)
            self._set_status(f"{label} cancelled")
        else:
            self.restoration_progress.setValue(0)
            self._set_status(f"{label} failed: {result.error}")

    def _stop_restoration_job(self, *, cancel: bool) -> None:
        self._job_timer.stop()
        if cancel and self._job is not None and not self._job.done:
            self._job.cancel()
        self._job = None
        self.cancel_button.setEnabled(False)
        self.restoration_button.setEnabled(self._has_restoration_paths)

    def show_original(self) -> None:
        source = self.session.document.metadata.get("source") or ""
        if source and self.viewport.load_image(source):
            self.show_original_button.setEnabled(False)
            self._set_status("Showing the original document")

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._stop_restoration_job(cancel=True)
        super().closeEvent(event)

    def _set_status(self, message: str) -> None:
        """Report an operation status without clearing the canvas."""
        self.operation_status_label.setText(message)
        self.status_changed.emit(message)


#: `HieEditorTab` was a trivial subclass with no added behavior (only a
#: docstring), used purely to give the tab a host-registry-friendly name
#: (Image-Toolkit desktop, settings relaunch lists, etc.) — a plain alias is
#: behaviorally identical (including `isinstance(x, HieTab)`) and avoids the
#: two classes drifting out of sync.
HieEditorTab = HieTab
