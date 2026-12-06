"""Send queued applications by email, paced.

At most one email goes out per `sending.min_minutes_between_sends`, and at
most `sending.max_sends_per_day` in a local day. An address gets one
application per `sending.address_cooldown_days`. Only drafts in the approved
style are sent. Without --live, messages are written as .eml files instead and
nothing in the database changes, so a dry run can be repeated.
"""

import asyncio
import smtplib
import ssl
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

from jobhunt.apply.applicant import Applicant
from jobhunt.config import Config
from jobhunt.config.models import ApplySending
from jobhunt.db import Database, Row, timestamp

SMTP_PASSWORD_ENV = "APPLY_SMTP_PASSWORD"  # noqa: S105 (a variable name)
_TIME = "%Y-%m-%dT%H:%M:%SZ"

_SENT = """
SELECT sent_at FROM applications
WHERE user_id = ? AND sent_at IS NOT NULL AND sent_at >= ?
ORDER BY sent_at DESC
"""

_QUEUED = """
SELECT id, to_address, subject, body, attempts FROM applications
WHERE user_id = ? AND status = 'queued' AND style_hash = ?
ORDER BY score DESC, id
"""

_RECENT_TO = """
SELECT 1 FROM applications
WHERE user_id = ? AND to_address = ? AND sent_at IS NOT NULL AND sent_at >= ? AND id != ?
LIMIT 1
"""


class Mailer(Protocol):
    def send(self, message: EmailMessage, key: str) -> None:
        """Deliver `message`; `key` names it (the application id). Raises on failure."""
        ...


class SmtpMailer:
    """Gmail (or any SMTP server with STARTTLS) with an app password."""

    def __init__(self, settings: ApplySending, user: str, password: str) -> None:
        self._settings = settings
        self._user = user
        self._password = password

    def send(self, message: EmailMessage, key: str) -> None:
        s = self._settings
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_seconds) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(self._user, self._password)
            smtp.send_message(message)


class OutboxMailer:
    """A dry run: each message becomes `<outbox>/application-<key>.eml`."""

    def __init__(self, outbox: Path) -> None:
        self.outbox = outbox
        self.written: list[Path] = []

    def send(self, message: EmailMessage, key: str) -> None:
        self.outbox.mkdir(parents=True, exist_ok=True)
        path = self.outbox / f"application-{key}.eml"
        path.write_bytes(message.as_bytes())
        self.written.append(path)


@dataclass
class SendReport:
    counts: Counter[str] = field(default_factory=Counter)
    details: list[str] = field(default_factory=list)


def build_message(applicant: Applicant, to: str, subject: str, body: str) -> EmailMessage:
    profile = applicant.profile
    message = EmailMessage()
    message["From"] = formataddr((profile.name, profile.email))
    message["To"] = to
    message["Reply-To"] = profile.email
    message["Subject"] = subject
    message["Message-ID"] = make_msgid(domain=profile.email.partition("@")[2])
    message.set_content(body)
    message.add_attachment(
        applicant.cv_bytes, maintype="application", subtype="pdf", filename=applicant.cv_pdf.name
    )
    return message


def _parse(value: object) -> datetime:
    return datetime.strptime(str(value), _TIME).replace(tzinfo=UTC)


def _day_start(now: datetime, zone: ZoneInfo) -> datetime:
    local = now.astimezone(zone)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


async def send_queued(
    db: Database,
    config: Config,
    applicant: Applicant,
    mailer: Mailer,
    approved_style: str,
    now: datetime,
    *,
    live: bool,
) -> SendReport:
    s = config.apply.sending
    user_id = applicant.profile.telegram_user_id
    report = SendReport()
    day_start = _day_start(now, ZoneInfo(config.app.timezone))
    gap = timedelta(minutes=s.min_minutes_between_sends)
    since = min(day_start, now - gap)
    sent = [_parse(r["sent_at"]) for r in await db.query(_SENT, (user_id, timestamp(since)))]
    today = sum(1 for t in sent if t >= day_start)
    last = max(sent, default=None)
    queued = await db.query(_QUEUED, (user_id, approved_style))
    report.counts["waiting"] = len(queued)
    for row in queued:
        if today >= s.max_sends_per_day:
            report.details.append(f"daily limit reached ({s.max_sends_per_day})")
            break
        if last is not None and now - last < gap:
            report.details.append(f"next send after {timestamp(last + gap)} (pacing)")
            break
        if await _on_cooldown(db, user_id, row, now - timedelta(days=s.address_cooldown_days)):
            report.counts["skipped"] += 1
            if live:
                await _finish(db, row, "skipped", now, error="address had an application recently")
            continue
        message = build_message(
            applicant, str(row["to_address"]), str(row["subject"]), str(row["body"])
        )
        try:
            await asyncio.to_thread(mailer.send, message, str(row["id"]))
        except (OSError, smtplib.SMTPException) as exc:
            report.counts["failed"] += 1
            report.details.append(f"application {row['id']!s}: {type(exc).__name__}")
            if live:
                attempts = int(str(row["attempts"])) + 1
                status = "failed" if attempts >= s.max_attempts else "queued"
                await _finish(db, row, status, now, error=type(exc).__name__, attempts=attempts)
            break
        report.counts["sent" if live else "dry_run"] += 1
        report.details.append(f"application {row['id']!s} -> {row['to_address']!s}")
        if live:
            await _finish(db, row, "sent", now, sent=True)
        today += 1
        last = now
    return report


async def _on_cooldown(db: Database, user_id: int, row: Row, since: datetime) -> bool:
    found = await db.query(_RECENT_TO, (user_id, row["to_address"], timestamp(since), row["id"]))
    return bool(found)


async def _finish(
    db: Database,
    row: Row,
    status: str,
    now: datetime,
    *,
    error: str | None = None,
    attempts: int | None = None,
    sent: bool = False,
) -> None:
    await db.execute(
        "UPDATE applications SET status = ?, last_error = ?, attempts = COALESCE(?, attempts),"
        " sent_at = COALESCE(?, sent_at), updated_at = ? WHERE id = ?",
        (status, error, attempts, timestamp(now) if sent else None, timestamp(now), row["id"]),
    )
