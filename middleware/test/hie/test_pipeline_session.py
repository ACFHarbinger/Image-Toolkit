import pytest
from middleware.src.hie.document import Document, FrameSequence
from middleware.src.hie.jobs import JobStatus
from middleware.src.hie.models import ModelProposal
from middleware.src.hie.pipeline import (
    PipelineProposal,
    PipelineSession,
    PipelineUnavailable,
    ProposalPipeline,
)
from middleware.src.hie.policies import Policy, PolicyProposal, PolicySpec


def test_pipeline_session_previews_then_accepts_into_undoable_history():
    session = PipelineSession(Document("doc-1", FrameSequence.still("image.png")))
    proposal = session.preview_policy("brush-assistant", {"stroke": [1, 2]})
    before = session.document.snapshot_id()
    record = session.accept(proposal)

    assert record.name == "brush-assistant"
    assert session.document.snapshot_id() != before
    assert session.document.metadata["accepted_proposals"]
    assert session.history.undo().snapshot_id() == before


def test_pipeline_session_uses_default_capability_registry():
    session = PipelineSession(Document("doc-1", FrameSequence.still("image.png")))
    assert "global-tone" in session.pipeline.capabilities()["policies"]
    assert "alpha-matting" in session.pipeline.capabilities()["models"]


def test_pipeline_session_dispatches_restoration_through_injected_pipeline():
    calls = []

    class FakeRestoration:
        def submit(self, operation, input_ref, *, backend, options):
            calls.append((operation, input_ref, backend, options))
            from middleware.src.hie.jobs import submit_job

            return submit_job(lambda _token, _report: None)

    session = PipelineSession(
        Document("doc-1", FrameSequence.still("image.png")),
        restoration=FakeRestoration(),
    )
    handle = session.submit_restoration("deblur", "image.png", backend="pillow", options={"strength": 0.5})
    assert handle.result(5).status is JobStatus.SUCCEEDED
    assert calls == [("deblur", "image.png", "pillow", {"strength": 0.5})]


class _RecordingPolicy(Policy):
    spec = PolicySpec("recording", "0", "test", "obs.v1", "act.v1")

    def __init__(self) -> None:
        self.feedback_calls: list[tuple[str, float]] = []

    def propose(self, observation):
        return PolicyProposal("p-1", "localized_tone", {"strength": 0.1}, 0.25)

    def feedback(self, proposal_id, reward):
        self.feedback_calls.append((proposal_id, reward))


def _session_with_recording_policy():
    policy = _RecordingPolicy()
    pipeline = ProposalPipeline()
    pipeline.register_policy("recording", policy)
    session = PipelineSession(Document("doc-1", FrameSequence.still("image.png")), pipeline=pipeline)
    return session, policy


def test_accept_sends_positive_feedback_to_the_policy():
    session, policy = _session_with_recording_policy()
    session.accept(session.preview_policy("recording", {}))
    assert policy.feedback_calls == [("p-1", 1.0)]


def test_reject_sends_negative_feedback_and_leaves_history_alone():
    session, policy = _session_with_recording_policy()
    document = session.document
    record = session.reject(session.preview_policy("recording", {}), reason="too strong")

    assert policy.feedback_calls == [("p-1", -1.0)]
    assert session.document is document
    assert session.rejected_proposals == (record,)
    assert record.to_dict() == {
        "kind": "policy",
        "name": "recording",
        "proposal": session.preview_policy("recording", {}).to_dict()["proposal"],
        "reason": "too strong",
    }


def test_failed_feedback_does_not_commit_the_acceptance():
    session, policy = _session_with_recording_policy()

    def refuse(_proposal_id, _reward):
        raise ValueError("refused")

    policy.feedback = refuse
    with pytest.raises(ValueError, match="refused"):
        session.accept(session.preview_policy("recording", {}))
    assert "accepted_proposals" not in session.document.metadata


def test_policy_feedback_for_unknown_policy_is_unavailable():
    with pytest.raises(PipelineUnavailable):
        ProposalPipeline().policy_feedback("missing", "p-1", 1.0)


def test_base_policy_feedback_validates_without_learning():
    policy = _RecordingPolicy()
    Policy.feedback(policy, "p-1", -1.0)
    with pytest.raises(ValueError):
        Policy.feedback(policy, "p-1", 1.5)
    with pytest.raises(ValueError):
        Policy.feedback(policy, "", 0.0)


def test_default_policies_accept_reject_feedback():
    session = PipelineSession(Document("doc-1", FrameSequence.still("image.png")))
    for name in session.pipeline.capabilities()["policies"]:
        session.reject(session.preview_policy(name, {"source": "test"}))
    assert len(session.rejected_proposals) == 3


def test_model_proposals_are_rejected_without_policy_feedback():
    session, policy = _session_with_recording_policy()
    proposal = PipelineProposal("model", "image-deblur", ModelProposal("deblur", 0.5))
    session.reject(proposal)
    session.accept(proposal)
    assert policy.feedback_calls == []
    assert session.rejected_proposals[0].name == "image-deblur"
