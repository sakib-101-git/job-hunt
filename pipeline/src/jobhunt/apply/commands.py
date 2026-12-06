"""`jobhunt apply ...`: the owner's application pipeline from the command line.

style          print a sample application in the current style, and its hash
approve-style  approve that style (--hash from `style`); nothing is drafted
               or sent before this, and a changed style needs approving again
draft          draft applications for the best new matches
send           send queued emails, paced (a dry run into an outbox without --live)
portal         write the portal applications to files to submit by hand
list / show    look at applications
mark           record a portal application as submitted, or skip one
sync           update the Google Sheet (when configured) and the Excel workbook
run            draft, send and sync in one go (what a schedule runs)
"""

import argparse
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from jobhunt.apply.applicant import Applicant, ApplicantError, applicant_path, load_applicant
from jobhunt.apply.draft import JobForDraft, SkillKeys, render, style_hash
from jobhunt.apply.drafting import draft_applications
from jobhunt.apply.sending import (
    SMTP_PASSWORD_ENV,
    Mailer,
    OutboxMailer,
    SmtpMailer,
    send_queued,
)
from jobhunt.apply.tracker import (
    SheetTracker,
    TrackerError,
    WorkbookTracker,
    mark_synced,
    tracker_rows,
)
from jobhunt.config import Config
from jobhunt.db import Database, get_kv, set_kv, timestamp

APPROVAL_KV_KEY = "apply_style_approved"
DEFAULT_OUTBOX = Path("output") / "apply-outbox"
DEFAULT_PORTAL_DIR = Path("output") / "portal"
DEFAULT_WORKBOOK = Path("output") / "applications.xlsx"
STATUSES = ("queued", "sent", "failed", "portal_ready", "submitted", "skipped")
MARKS = ("submitted", "skipped")

# Shown by `style` when the owner has no match yet to draft for.
SAMPLE_JOB = JobForDraft(
    title="Machine Learning Engineer",
    company="Example Labs",
    required_skills=["Python", "RAG", "FastAPI"],
    preferred_skills=["Docker", "PostgreSQL"],
    primary_domain=None,
)


class ApplyError(Exception):
    """A command can't go ahead (no approval, a missing setting, ...)."""


Write = Callable[[str], None]


@dataclass(frozen=True)
class Context:
    db: Database
    config: Config
    environ: Mapping[str, str]
    write: Write
    now: datetime

    def applicant(self) -> Applicant:
        return load_applicant(applicant_path(self.config.root, self.environ))

    def path(self, value: Path | None, default: Path) -> Path:
        chosen = value or default
        return chosen if chosen.is_absolute() else self.config.root / chosen


async def _approved(ctx: Context, applicant: Applicant) -> str:
    current = style_hash(ctx.config.apply.draft, applicant)
    approved = await get_kv(ctx.db, APPROVAL_KV_KEY)
    if approved != current:
        raise ApplyError(
            f"style {current} is not approved: read `jobhunt apply style`, then run "
            f"`jobhunt apply approve-style --hash {current}`"
        )
    return current


async def _sample_job(ctx: Context, user_id: int, job_id: int | None) -> JobForDraft:
    sql = (
        "SELECT j.title, j.company, f.facts_json, d.domain_slug FROM matches m"
        " JOIN jobs j ON j.id = m.job_id LEFT JOIN job_facts f ON f.job_id = j.id"
        " LEFT JOIN job_domains d ON d.job_id = j.id AND d.is_primary = 1"
        " WHERE m.user_id = ? AND (? IS NULL OR j.id = ?) ORDER BY m.score DESC LIMIT 1"
    )
    rows = await ctx.db.query(sql, (user_id, job_id, job_id))
    if not rows:
        if job_id is not None:
            raise ApplyError(f"job {job_id} has no match for the applicant")
        return SAMPLE_JOB
    facts = json.loads(str(rows[0]["facts_json"])) if rows[0]["facts_json"] else {}
    return JobForDraft(
        title=str(rows[0]["title"]),
        company=str(rows[0]["company"]) if rows[0]["company"] else None,
        required_skills=facts.get("required_skills", []),
        preferred_skills=facts.get("preferred_skills", []),
        primary_domain=str(rows[0]["domain_slug"]) if rows[0]["domain_slug"] else None,
    )


async def style(ctx: Context, job_id: int | None) -> int:
    applicant = ctx.applicant()
    job = await _sample_job(ctx, applicant.profile.telegram_user_id, job_id)
    draft = render(job, applicant, ctx.config.apply.draft, SkillKeys(ctx.config.skills))
    current = style_hash(ctx.config.apply.draft, applicant)
    approved = await get_kv(ctx.db, APPROVAL_KV_KEY) == current
    ctx.write(f"Subject: {draft.subject}\nAttachment: {applicant.cv_pdf.name}\n")
    ctx.write(draft.body)
    ctx.write(f"style {current}: {'approved' if approved else 'NOT approved'}")
    if not approved:
        ctx.write(f"approve it with: jobhunt apply approve-style --hash {current}")
    return 0


async def approve_style(ctx: Context, given: str) -> int:
    current = style_hash(ctx.config.apply.draft, ctx.applicant())
    if given != current:
        raise ApplyError(f"the current style is {current}, not {given}: read it again first")
    await set_kv(ctx.db, APPROVAL_KV_KEY, current, ctx.now)
    ctx.write(f"style {current} approved")
    return 0


async def draft(ctx: Context) -> int:
    applicant = ctx.applicant()
    await _approved(ctx, applicant)
    report = await draft_applications(ctx.db, ctx.config, applicant, ctx.now)
    for outcome, count in sorted(report.counts.items()):
        ctx.write(f"{count:5} {outcome}")
    if not report.counts:
        ctx.write("no new matches to apply to")
    return 0


def _mailer(ctx: Context, applicant: Applicant, live: bool, outbox: Path | None) -> Mailer:
    if not live:
        return OutboxMailer(ctx.path(outbox, DEFAULT_OUTBOX))
    password = ctx.environ.get(SMTP_PASSWORD_ENV, "")
    if not password:
        raise ApplyError(f"--live needs {SMTP_PASSWORD_ENV} (a Gmail app password)")
    return SmtpMailer(ctx.config.apply.sending, applicant.profile.email, password)


async def send(ctx: Context, live: bool, outbox: Path | None) -> int:
    applicant = ctx.applicant()
    approved = await _approved(ctx, applicant)
    mailer = _mailer(ctx, applicant, live, outbox)
    report = await send_queued(ctx.db, ctx.config, applicant, mailer, approved, ctx.now, live=live)
    for line in report.details:
        ctx.write(line)
    for outcome, count in sorted(report.counts.items()):
        ctx.write(f"{count:5} {outcome}")
    if isinstance(mailer, OutboxMailer) and mailer.written:
        ctx.write(f"dry run: wrote {len(mailer.written)} message(s) to {mailer.outbox}")
    return 1 if report.counts["failed"] else 0


async def portal(ctx: Context, out: Path | None) -> int:
    applicant = ctx.applicant()
    directory = ctx.path(out, DEFAULT_PORTAL_DIR)
    rows = await ctx.db.query(
        "SELECT a.id, a.score, a.apply_url, a.subject, a.body, j.title, j.company,"
        " j.location_raw, j.deadline FROM applications a JOIN jobs j ON j.id = a.job_id"
        " WHERE a.user_id = ? AND a.status = 'portal_ready' ORDER BY a.score DESC, a.id",
        (applicant.profile.telegram_user_id,),
    )
    directory.mkdir(parents=True, exist_ok=True)
    for row in rows:
        path = directory / f"application-{row['id']!s}.txt"
        path.write_text(
            f"{row['title']!s} | {row['company'] or '-'!s} | {row['location_raw'] or '-'!s}\n"
            f"Score: {row['score']!s}  Deadline: {row['deadline'] or '-'!s}\n"
            f"Apply here: {row['apply_url']!s}\n"
            f"Upload: {applicant.cv_pdf}\n"
            f"When done: jobhunt apply mark {row['id']!s} submitted\n\n"
            f"--- Cover letter (subject: {row['subject']!s}) ---\n\n{row['body']!s}",
            encoding="utf-8",
        )
        ctx.write(f"{row['id']!s:>6}  {float(str(row['score'])):4.1f}  {row['title']!s}  {path}")
    ctx.write(f"{len(rows)} portal application(s) in {directory}")
    return 0


async def list_applications(ctx: Context, status: str | None) -> int:
    applicant = ctx.applicant()
    rows = await ctx.db.query(
        "SELECT a.id, a.status, a.channel, a.score, a.to_address, j.title, j.company"
        " FROM applications a JOIN jobs j ON j.id = a.job_id"
        " WHERE a.user_id = ? AND (? IS NULL OR a.status = ?) ORDER BY a.id",
        (applicant.profile.telegram_user_id, status, status),
    )
    for r in rows:
        target = r["to_address"] or "portal"
        ctx.write(
            f"{r['id']!s:>6}  {r['status']!s:12}  {float(str(r['score'])):4.1f}  "
            f"{r['title']!s} | {r['company'] or '-'!s} | {target!s}"
        )
    ctx.write(f"{len(rows)} application(s)")
    return 0


async def show(ctx: Context, application_id: int) -> int:
    applicant = ctx.applicant()
    rows = await ctx.db.query(
        "SELECT * FROM applications WHERE id = ? AND user_id = ?",
        (application_id, applicant.profile.telegram_user_id),
    )
    if not rows:
        raise ApplyError(f"no application {application_id}")
    r = rows[0]
    ctx.write(
        f"#{r['id']!s} {r['status']!s} via {r['channel']!s}: {r['to_address'] or r['apply_url']!s}"
    )
    if r["evidence"]:
        ctx.write(f"Address found in: {r['evidence']!s}")
    ctx.write(f"Subject: {r['subject']!s}\n\n{r['body']!s}")
    return 0


async def mark(ctx: Context, application_id: int, status: str) -> int:
    applicant = ctx.applicant()
    allowed = (
        "('portal_ready')" if status == "submitted" else "('queued', 'portal_ready', 'failed')"
    )
    result = await ctx.db.execute(
        f"UPDATE applications SET status = ?, updated_at = ?"  # noqa: S608 (fixed text)
        f" WHERE id = ? AND user_id = ? AND status IN {allowed}",
        (status, timestamp(ctx.now), application_id, applicant.profile.telegram_user_id),
    )
    if not result.changes:
        raise ApplyError(f"application {application_id} can't be marked {status}")
    ctx.write(f"application {application_id}: {status}")
    return 0


async def sync(ctx: Context, workbook: Path | None, sheet: bool) -> int:
    applicant = ctx.applicant()
    user_id = applicant.profile.telegram_user_id
    columns = ctx.config.apply.tracker.columns
    book = WorkbookTracker(ctx.path(workbook, DEFAULT_WORKBOOK))
    await book.upsert(columns, await tracker_rows(ctx.db, user_id, columns, unsynced_only=False))
    ctx.write(f"workbook: {book.path}")
    tracker = SheetTracker.from_env(ctx.environ, ctx.config.apply.tracker) if sheet else None
    if tracker is None:
        ctx.write("Google Sheet: not configured (APPLY_TRACKER_URL), skipped")
        return 0
    try:
        rows = await tracker_rows(ctx.db, user_id, columns, unsynced_only=True)
        await tracker.upsert(columns, rows)
    finally:
        await tracker.aclose()
    await mark_synced(ctx.db, [row[0] for row in rows], ctx.now)
    ctx.write(f"Google Sheet: {len(rows)} row(s) updated")
    return 0


async def run(ctx: Context, live: bool, workbook: Path | None, outbox: Path | None) -> int:
    status = await draft(ctx)
    status |= await send(ctx, live, outbox)
    status |= await sync(ctx, workbook, sheet=live)
    return status


def add_parser(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    apply = commands.add_parser("apply", help="the owner's applications: draft, send, track")
    sub = apply.add_subparsers(dest="apply_command", required=True)
    st = sub.add_parser("style", help="print a sample application and its style hash")
    st.add_argument("--job", type=int, metavar="JOB_ID", help="draft for this job instead")
    ap = sub.add_parser("approve-style", help="approve the style that `style` printed")
    ap.add_argument("--hash", required=True, dest="style_hash")
    sub.add_parser("draft", help="draft applications for the best new matches")
    se = sub.add_parser("send", help="send queued emails, paced (dry run without --live)")
    se.add_argument("--live", action="store_true", help="really send, over SMTP")
    se.add_argument("--outbox", type=Path, help=f"dry-run folder ({DEFAULT_OUTBOX})")
    po = sub.add_parser("portal", help="write portal applications to files")
    po.add_argument("--out", type=Path, help=f"folder ({DEFAULT_PORTAL_DIR})")
    li = sub.add_parser("list", help="list applications")
    li.add_argument("--status", choices=STATUSES)
    sh = sub.add_parser("show", help="print one application")
    sh.add_argument("id", type=int)
    ma = sub.add_parser("mark", help="mark a portal application submitted, or skip one")
    ma.add_argument("id", type=int)
    ma.add_argument("status", choices=MARKS)
    sy = sub.add_parser("sync", help="update the Google Sheet and the Excel workbook")
    sy.add_argument("--xlsx", type=Path, help=f"workbook ({DEFAULT_WORKBOOK})")
    sy.add_argument("--no-sheet", action="store_true", help="only the workbook")
    ru = sub.add_parser("run", help="draft, send and sync (dry run without --live)")
    ru.add_argument("--live", action="store_true", help="really send, and update the sheet")
    ru.add_argument("--xlsx", type=Path, help=f"workbook ({DEFAULT_WORKBOOK})")
    ru.add_argument("--outbox", type=Path, help=f"dry-run folder ({DEFAULT_OUTBOX})")


async def dispatch(args: argparse.Namespace, ctx: Context) -> int:
    command = args.apply_command
    if command == "style":
        return await style(ctx, args.job)
    if command == "approve-style":
        return await approve_style(ctx, args.style_hash)
    if command == "draft":
        return await draft(ctx)
    if command == "send":
        return await send(ctx, args.live, args.outbox)
    if command == "portal":
        return await portal(ctx, args.out)
    if command == "list":
        return await list_applications(ctx, args.status)
    if command == "show":
        return await show(ctx, args.id)
    if command == "mark":
        return await mark(ctx, args.id, args.status)
    if command == "sync":
        return await sync(ctx, args.xlsx, sheet=not args.no_sheet)
    if command == "run":
        return await run(ctx, args.live, args.xlsx, args.outbox)
    raise AssertionError(f"unhandled apply command {command!r}")


ERRORS = (ApplyError, ApplicantError, TrackerError)


def context(db: Database, config: Config, write: Write) -> Context:
    return Context(db, config, os.environ, write, datetime.now(UTC))
