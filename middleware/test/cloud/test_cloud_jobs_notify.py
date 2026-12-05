"""Desktop, webhook, and email notices when a job finishes (#839)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from middleware.src.cloud.engine import EngineSettings, JobEngine
from middleware.src.cloud.notify import (
    Delivery,
    Notifier,
    email_ok,
    notice_for,
    notify_send,
    publish_terminal,
    sendmail_send,
    webhook_ok,
)
from middleware.src.cloud.reconciler import RUNTIME_CAP_REASON, SPEND_CAP_REASON, Transition
from middleware.src.cloud.service import CloudJobService
from middleware.src.cloud.settings import CloudSettings
from middleware.src.cloud.state import JobState


class _Jobs:
    def __init__(self, title: str = "Extract") -> None:
        self.title = title
        self.events: list[tuple[str, dict]] = []
        self.spec_error = False

    def spec(self, job_id: str):
        if self.spec_error:
            raise RuntimeError("store closed")
        return SimpleNamespace(title=self.title)

    def event(self, job_id: str, type_: str, data: dict | None = None) -> None:
        self.events.append((type_, data or {}))


def _channels(settings: CloudSettings, **overrides):
    desktop: list = []
    posts: list = []
    mail: list = []

    def on_desktop(notice) -> None:
        desktop.append(notice)

    def on_post(url: str, payload: bytes) -> None:
        posts.append((url, payload))

    def on_mail(to: str, subject: str, body: str) -> None:
        mail.append((to, subject, body))

    notifier = Notifier(settings, desktop=overrides.get("desktop", on_desktop),
                        post=overrides.get("post", on_post),
                        send_mail=overrides.get("send_mail", on_mail))
    return notifier, desktop, posts, mail


def test_notice_kinds_cover_success_failure_and_caps_only():
    done = notice_for("j1", JobState.SUCCEEDED, "all shards collected", "Extract")
    failed = notice_for("j1", JobState.FAILED, "submit failed")
    spend = notice_for("j1", JobState.FAILED, f"{SPEND_CAP_REASON} (1 shard output(s) not collected)")
    runtime = notice_for("j1", JobState.FAILED, RUNTIME_CAP_REASON)
    assert done is not None and done.kind.value == "completed" and "Extract" in done.title
    assert failed is not None and failed.kind.value == "failed"
    assert spend is not None and spend.kind.value == "cap_hit" and spend.body.startswith(SPEND_CAP_REASON)
    assert runtime is not None and runtime.kind.value == "cap_hit"
    assert notice_for("j1", JobState.CANCELLED, "cancelled") is None
    assert notice_for("j1", JobState.CANCELLED, "force stopped") is None


def test_configured_channels_all_receive_the_notice_and_a_failure_does_not_block_the_rest():
    def boom(notice) -> None:
        raise OSError("https://hooks.example/secret-token refused")

    settings = CloudSettings(
        notify_desktop=True,
        notify_webhook_url="https://hooks.example/jobs",
        notify_email="ops@example.com",
    )
    notifier, desktop, posts, mail = _channels(settings, desktop=boom)
    notice = notice_for("job-9", JobState.SUCCEEDED, "all shards collected", "Extract")
    assert notice is not None
    deliveries = notifier.deliver(notice)
    assert [d.status for d in deliveries] == ["failed", "sent", "sent"]
    assert all(isinstance(d, Delivery) for d in deliveries)
    assert "secret-token" not in deliveries[0].detail
    assert posts and posts[0][0] == "https://hooks.example/jobs"
    body = json.loads(posts[0][1])
    assert body["job_id"] == "job-9" and body["kind"] == "completed"
    assert "secret" not in json.dumps(body)
    assert mail == [("ops@example.com", notice.title, notice.body)]
    assert desktop == []


def test_disabled_and_blank_channels_are_skipped_and_bad_addresses_are_not_sent():
    settings = CloudSettings(notify_desktop=False, notify_webhook_url="file:///tmp/x", notify_email="bad\nBcc: x@y.z")
    notifier, desktop, posts, mail = _channels(settings)
    notice = notice_for("j", JobState.FAILED, "submit failed")
    assert notice is not None
    deliveries = {d.channel: d for d in notifier.deliver(notice)}
    assert deliveries["desktop"].status == "skipped" and deliveries["desktop"].detail == "disabled"
    assert deliveries["webhook"].status == "failed"
    assert deliveries["webhook"].detail == "webhook URL must be http or https"
    assert "file:" not in deliveries["webhook"].detail
    assert deliveries["email"].status == "failed" and deliveries["email"].detail == "invalid email address"
    assert desktop == [] and posts == [] and mail == []
    assert not webhook_ok("http://\n") and not webhook_ok("ftp://example.com/hook")
    assert webhook_ok("https://example.com/hook")
    assert not email_ok("ops@example.com\nBcc: x") and email_ok("ops@example.com")


def test_publish_records_the_notice_and_stays_quiet_for_cancel_and_a_missing_notifier():
    settings = CloudSettings(notify_desktop=False, notify_webhook_url="https://hooks.example/j")
    notifier, _, posts, _ = _channels(settings)
    jobs = _Jobs("Extract")
    publish_terminal(notifier, jobs, "j1", JobState.SUCCEEDED, "all shards collected")
    assert posts and jobs.events[0][0] == "notification"
    assert jobs.events[0][1]["kind"] == "completed"
    assert jobs.events[0][1]["channels"][1] == {"channel": "webhook", "status": "sent"}
    publish_terminal(notifier, jobs, "j1", JobState.CANCELLED, "cancelled")
    publish_terminal(None, jobs, "j1", JobState.FAILED, "submit failed")
    assert len(jobs.events) == 1


def test_publish_still_notifies_when_the_title_cannot_be_read_and_swallows_a_record_failure():
    settings = CloudSettings(notify_desktop=False, notify_email="ops@example.com")
    notifier, _, _, mail = _channels(settings)
    jobs = _Jobs()
    jobs.spec_error = True

    def refuse(job_id, type_, data=None):
        raise RuntimeError("disk full")

    jobs.event = refuse  # type: ignore[method-assign]
    publish_terminal(notifier, jobs, "j1", JobState.FAILED, SPEND_CAP_REASON)
    assert mail and mail[0][0] == "ops@example.com"
    assert "j1" in mail[0][1]


def test_local_binaries_are_skipped_when_absent_and_do_not_receive_header_injection():
    notice = notice_for("j", JobState.SUCCEEDED, "done")
    assert notice is not None

    def missing(name: str) -> None:
        return None

    with pytest.raises(Exception, match="notify-send not on PATH"):
        notify_send(notice, which=missing)
    with pytest.raises(Exception, match="sendmail not on PATH"):
        sendmail_send("ops@example.com", "subject", "body", which=missing)

    sent: list = []

    def runner(argv, **kwargs):
        sent.append((argv, kwargs.get("input")))
        return SimpleNamespace(returncode=0)

    sendmail_send("ops@example.com", "sub\nject", "line\nbody", which=lambda name: "/usr/sbin/sendmail", runner=runner)
    assert sent[0][0] == ["sendmail", "-t"]
    raw = sent[0][1].decode()
    assert "\nject" not in raw
    assert raw.startswith("To: ops@example.com\nSubject: sub ject\n")


class _DB:
    def __init__(self) -> None:
        self.in_transaction = False

    def begin(self) -> None:
        self.in_transaction = True

    def commit(self) -> None:
        self.in_transaction = False

    def rollback(self) -> None:
        self.in_transaction = False


class _Repo:
    def __init__(self, state: JobState) -> None:
        self.state_now = state
        self.events: list = []
        self.released = False

    def state(self, job_id: str) -> JobState:
        return self.state_now

    def transition(self, job_id: str, to: JobState, reason: str = "") -> None:
        from middleware.src.cloud.state import check_transition
        if self.state_now is to:
            return
        check_transition(self.state_now, to)
        self.state_now = to

    def spec(self, job_id: str):
        return SimpleNamespace(title="Extract")

    def event(self, job_id: str, type_: str, data=None) -> None:
        self.events.append((type_, data))


def test_engine_publishes_once_when_a_job_actually_reaches_a_terminal_state():
    repo = _Repo(JobState.SETTLING)
    store = SimpleNamespace(db=_DB(), jobs=repo, ledger=SimpleNamespace(release_reservation=lambda job: None))
    settings = CloudSettings(notify_desktop=False, notify_webhook_url="https://hooks.example/j")
    notifier, _, posts, _ = _channels(settings)
    engine = JobEngine(store, {}, EngineSettings(owner="it"), notifier=notifier)
    engine._apply("j1", [Transition(JobState.SUCCEEDED, "all shards collected")], None)
    assert len(posts) == 1 and repo.events[-1][1]["kind"] == "completed"
    engine._apply("j1", [Transition(JobState.SUCCEEDED, "all shards collected")], None)
    assert len(posts) == 1


def test_service_installs_the_settings_notifier_and_keeps_one_the_caller_set():
    engine = JobEngine(SimpleNamespace(), {}, EngineSettings(owner="it"))
    service = CloudJobService(engine, CloudSettings(notify_email="ops@example.com"), catalogue=None)
    assert service.engine.notifier.settings.notify_email == "ops@example.com"
    custom = Notifier(CloudSettings(notify_desktop=False))
    other = JobEngine(SimpleNamespace(), {}, EngineSettings(owner="it"), notifier=custom)
    again = CloudJobService(other, CloudSettings(), catalogue=None)
    assert again.engine.notifier is custom
