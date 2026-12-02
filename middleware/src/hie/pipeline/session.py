"""Stateful orchestration session shared by embedded and standalone hosts."""

from __future__ import annotations

from typing import Any

from middleware.src.hie.document import Document, DocumentHistory
from middleware.src.hie.jobs import RestorationResult
from middleware.src.hie.jobs.base import JobHandle

from .acceptance import AcceptedProposal, ProposalAcceptanceService, RejectedProposal
from .defaults import build_default_pipeline
from .orchestrator import PipelineProposal, ProposalPipeline
from .restoration import RestorationPipeline

ACCEPT_REWARD = 1.0
REJECT_REWARD = -1.0


class PipelineSession:
    """Own the active document history and proposal registry for one editor."""

    def __init__(
        self,
        document: Document,
        *,
        pipeline: ProposalPipeline | None = None,
        restoration: RestorationPipeline | None = None,
    ) -> None:
        self.history = DocumentHistory(document)
        self.pipeline = pipeline if pipeline is not None else build_default_pipeline()
        self.restoration = restoration if restoration is not None else RestorationPipeline()
        self._acceptance = ProposalAcceptanceService()
        self._rejected: list[RejectedProposal] = []

    @property
    def document(self) -> Document:
        return self.history.current

    @property
    def rejected_proposals(self) -> tuple[RejectedProposal, ...]:
        """Rejections made in this session, oldest first."""
        return tuple(self._rejected)

    def preview_policy(self, name: str, observation: dict[str, Any]) -> PipelineProposal:
        """Create an inspectable policy proposal without changing the document."""
        return self.pipeline.policy_proposal(name, observation)

    def accept(self, proposal: PipelineProposal) -> AcceptedProposal:
        """Explicitly accept a proposal and record it in undoable history.

        Policy feedback goes first so a policy that refuses it leaves the
        document untouched.
        """
        self._send_feedback(proposal, ACCEPT_REWARD)
        _, record = self._acceptance.accept(self.history, proposal)
        return record

    def reject(self, proposal: PipelineProposal, reason: str | None = None) -> RejectedProposal:
        """Explicitly reject a proposal: negative policy feedback plus an audit entry.

        The audit lives on the session, not in document history: a rejection
        changes nothing in the document, so an undo step for it would be noise.
        """
        self._send_feedback(proposal, REJECT_REWARD)
        record = RejectedProposal(proposal.kind, proposal.name, proposal.to_dict()["proposal"], reason)
        self._rejected.append(record)
        return record

    def submit_restoration(
        self,
        operation: str,
        input_ref: str,
        *,
        backend: str = "pillow",
        options: dict[str, Any] | None = None,
    ) -> JobHandle[RestorationResult]:
        """Submit a cancellable restoration preview for the active editor session."""
        return self.restoration.submit(operation, input_ref, backend=backend, options=options)

    def _send_feedback(self, proposal: PipelineProposal, reward: float) -> None:
        # Model adapters have no feedback channel; only policies learn.
        if proposal.kind != "policy":
            return
        self.pipeline.policy_feedback(proposal.name, proposal.proposal.proposal_id, reward)
