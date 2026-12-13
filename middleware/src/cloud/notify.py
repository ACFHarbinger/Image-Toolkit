"""Desktop, webhook, and email notices when a cloud job finishes (#839).

The desktop session hears about completion, failure, and cap hits. A webhook
or email address covers the case where that session is off. Both are
settings. Delivery is best-effort: a missing ``notify-send`` or ``sendmail``,
or a webhook that does not answer, is recorded and does not move the job.
Nothing here spends money or holds a provider credential.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Optional

from .reconciler import RUNTIME_CAP_REASON, SPEND_CAP_REASON
from .settings import CloudSettings
from .state import JobState

log = logging.getLogger(__name__)

_TIMEOUT_S = 5.0
_EMAIL = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
_CAP_PREFIXES = (RUNTIME_CAP_REASON, SPEND_CAP_REASON)
_SAFE_DETAILS = frozenset({
    "disabled",
    "not configured",
    "notify-send not on PATH",
    "sendmail not on PATH",
    "webhook URL must be http or https",
    "invalid email address",
    "unavailable",
    "delivery failed",
})


class ChannelUnavailable(RuntimeError):
    """The local binary this channel needs is not installed."""


class NoticeKind(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    CAP_HIT = "cap_hit"


@dataclass(frozen=True)
class Notice:
    kind: NoticeKind
    job_id: str
    title: str
    body: str


@dataclass(frozen=True)
class Delivery:
    channel: str
    status: str  # sent, skipped, failed
    detail: str = ""


def notice_for(job_id: str, state: JobState, reason: str, title: str = "") -> Optional[Notice]:
    """A notice for a terminal success or failure. Cancel is the user's own action."""
    if state is JobState.FAILED and reason.startswith(_CAP_PREFIXES):
        kind = NoticeKind.CAP_HIT
    elif state is JobState.SUCCEEDED:
        kind = NoticeKind.COMPLETED
    elif state is JobState.FAILED:
        kind = NoticeKind.FAILED
    else:
        return None
    label = {NoticeKind.COMPLETED: "finished", NoticeKind.FAILED: "failed",
             NoticeKind.CAP_HIT: "hit a cap"}[kind]
    name = title.strip() or job_id
    headline = _clip(f"Cloud job {name} {label}", 120, newlines=False) or "Cloud job"
    detail = _clip(reason, 500, newlines=True) or kind.value
    return Notice(kind, job_id, headline, detail)


def webhook_ok(url: str) -> bool:
    if not url or any(ch in url for ch in "\r\n\x00"):
        return False
    parts = urllib.parse.urlsplit(url)
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def email_ok(address: str) -> bool:
    return ".." not in address and _EMAIL.fullmatch(address) is not None


def notify_send(notice: Notice, *, which: Optional[Callable[..., Optional[str]]] = None,
                runner: Optional[Callable[..., Any]] = None) -> None:
    which = shutil.which if which is None else which
    runner = subprocess.run if runner is None else runner
    if which("notify-send") is None:
        raise ChannelUnavailable("notify-send not on PATH")
    result = runner(
        ["notify-send", notice.title, notice.body], timeout=_TIMEOUT_S, capture_output=True, check=False,
    )
    if result.returncode != 0:
        raise RuntimeError("delivery failed")


def post_webhook(url: str, payload: bytes, *, timeout: float = _TIMEOUT_S,
                 opener: Callable[..., Any] = urllib.request.urlopen) -> None:
    if not webhook_ok(url):
        raise ValueError("webhook URL must be http or https")
    request = urllib.request.Request(
        url, data=payload, headers={"Content-Type": "application/json"}, method="POST",
    )
    with opener(request, timeout=timeout) as response:
        response.read(1024)


def sendmail_send(to: str, subject: str, body: str, *, which: Optional[Callable[..., Optional[str]]] = None,
                  runner: Optional[Callable[..., Any]] = None) -> None:
    which = shutil.which if which is None else which
    runner = subprocess.run if runner is None else runner
    if not email_ok(to):
        raise ValueError("invalid email address")
    if which("sendmail") is None:
        raise ChannelUnavailable("sendmail not on PATH")
    subject = subject.replace("\r", " ").replace("\n", " ")
    message = f"To: {to}\nSubject: {subject}\n\n{body}\n"
    result = runner(
        ["sendmail", "-t"], input=message.encode(), timeout=_TIMEOUT_S, capture_output=True, check=False,
    )
    if result.returncode != 0:
        raise RuntimeError("delivery failed")


def _clip(text: str, limit: int, *, newlines: bool) -> str:
    kept: list[str] = []
    for ch in text:
        if (ch == "\n" and newlines) or ch.isprintable():
            kept.append(ch)
        else:
            kept.append(" ")
    out = "".join(kept).strip()
    if len(out) <= limit:
        return out
    return out[: limit - 1] + "…"


def _payload(notice: Notice) -> bytes:
    return json.dumps(
        {"body": notice.body, "job_id": notice.job_id, "kind": notice.kind.value, "title": notice.title},
        sort_keys=True,
    ).encode()


def _one(channel: str, enabled: bool, fn: Callable[[], None], disabled: str) -> Delivery:
    if not enabled:
        return Delivery(channel, "skipped", disabled)
    try:
        fn()
    except ChannelUnavailable as exc:
        detail = str(exc)
        return Delivery(channel, "skipped", detail if detail in _SAFE_DETAILS else "unavailable")
    except Exception as exc:
        detail = str(exc)
        return Delivery(channel, "failed", detail if detail in _SAFE_DETAILS else "delivery failed")
    return Delivery(channel, "sent", "")


@dataclass
class Notifier:
    settings: CloudSettings
    desktop: Callable[[Notice], None] = notify_send
    post: Callable[[str, bytes], None] = post_webhook
    send_mail: Callable[[str, str, str], None] = sendmail_send

    def deliver(self, notice: Notice) -> tuple[Delivery, ...]:
        return (
            _one("desktop", self.settings.notify_desktop, lambda: self.desktop(notice), "disabled"),
            _one("webhook", bool(self.settings.notify_webhook_url.strip()), lambda: self._webhook(notice),
                 "not configured"),
            _one("email", bool(self.settings.notify_email.strip()), lambda: self._email(notice), "not configured"),
        )

    def _webhook(self, notice: Notice) -> None:
        url = self.settings.notify_webhook_url.strip()
        if not webhook_ok(url):
            raise ValueError("webhook URL must be http or https")
        self.post(url, _payload(notice))

    def _email(self, notice: Notice) -> None:
        to = self.settings.notify_email.strip()
        if not email_ok(to):
            raise ValueError("invalid email address")
        self.send_mail(to, notice.title, notice.body)


def notifier_from_settings(settings: CloudSettings) -> Notifier:
    return Notifier(settings)


def publish_terminal(notifier: Optional[Notifier], jobs: Any, job_id: str, state: JobState, reason: str) -> None:
    """Deliver one notice for a transition into a terminal state, then record it.

    A second tick does not call this: the engine only publishes when the state
    actually changed. Cancel stays quiet.
    """
    if notifier is None:
        return
    title = ""
    try:
        title = jobs.spec(job_id).title or ""
    except Exception:
        title = ""
    notice = notice_for(job_id, state, reason, title)
    if notice is None:
        return
    deliveries = notifier.deliver(notice)
    try:
        jobs.event(job_id, "notification", {
            "kind": notice.kind.value,
            "channels": [{"channel": item.channel, "status": item.status} for item in deliveries],
        })
    except Exception:
        log.warning("cloud job %s: notification event was not recorded", job_id)
