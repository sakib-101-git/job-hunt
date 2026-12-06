"""The owner's application pipeline: applicant grounding, routes, drafts,
style approval, paced sending and the trackers. No real email or sheet: SMTP
is a fake mailer and the sheet an httpx mock."""

import json
import smtplib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx
import pytest
from openpyxl import load_workbook

from jobhunt import cli
from jobhunt.apply import commands
from jobhunt.apply.applicant import Applicant, ApplicantError, load_applicant
from jobhunt.apply.channel import find_route
from jobhunt.apply.draft import JobForDraft, SkillKeys, choose_facts, render, style_hash
from jobhunt.apply.drafting import draft_applications
from jobhunt.apply.sending import OutboxMailer, build_message, send_queued
from jobhunt.apply.tracker import SheetTracker, TrackerError, WorkbookTracker
from jobhunt.config import Config
from jobhunt.db import SqliteBackend, apply_migrations, set_kv
from jobhunt.extract.schema import JobFacts

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 6, 6, 0, tzinfo=UTC)  # 12:00 in Dhaka
OWNER = 42

CV_TEXT = """Asha Rahman
Chattogram | +880-1700000000 | asha.dev@example.net | github.com/asha-dev
B.Sc. in Computer Science and Engineering
TECHNICAL SKILLS
Languages: Python, TypeScript, SQL
Backend: FastAPI, PostgreSQL, Docker
AI: RAG, LangChain
PROJECTS
Ledger: invoice search assistant
  RAG assistant over 10,000 invoices with
  hybrid search; 95 pytest tests.
Shipit: deploy dashboard
  FastAPI service with PostgreSQL that tracks
  deployments for 3 teams.
Pixel: image tagger
  Tags product photos with a CNN.
"""


def applicant_yaml(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "telegram_user_id": OWNER,
        "name": "Asha Rahman",
        "email": "asha.dev@example.net",
        "phone": "+880-1700000000",
        "links": ["https://github.com/asha-dev"],
        "cv_pdf": "cv.pdf",
        "cv_text": "cv.txt",
        "intro": "I am a CSE graduate.",
        "skills": ["Python", "FastAPI", "PostgreSQL", "Docker", "RAG", "TypeScript"],
        "facts": [
            {"id": "pixel", "label": "Pixel: image tagger",
             "text": "Tags product photos with a CNN.", "domains": ["computer-vision"]},
            {"id": "shipit", "label": "Shipit: deploy dashboard",
             "text": "FastAPI service with PostgreSQL that tracks deployments for 3 teams.",
             "skills": ["FastAPI", "PostgreSQL"], "domains": ["software-engineering"]},
            {"id": "ledger", "label": "Ledger: invoice search assistant",
             "text": "RAG assistant over 10,000 invoices with hybrid search; 95 pytest tests.",
             "skills": ["RAG", "Python"], "domains": ["ai-ml"]},
        ],
    }  # fmt: skip
    data.update(changes)
    return data


def write_applicant(directory: Path, **changes: Any) -> Path:
    (directory / "cv.txt").write_text(CV_TEXT, encoding="utf-8")
    (directory / "cv.pdf").write_bytes(b"%PDF-1.4 fake")
    path = directory / "applicant.yaml"
    path.write_text(json.dumps(applicant_yaml(**changes)), encoding="utf-8")
    return path


@pytest.fixture
def applicant(tmp_path: Path) -> Applicant:
    return load_applicant(write_applicant(tmp_path))


# --- applicant ------------------------------------------------------------------


def test_applicant_loads_and_is_grounded(applicant: Applicant) -> None:
    assert [f.id for f in applicant.profile.facts] == ["pixel", "shipit", "ledger"]
    assert applicant.cv_bytes.startswith(b"%PDF")
    assert applicant.signature.splitlines()[:2] == ["Asha Rahman", "asha.dev@example.net"]


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"skills": ["Python", "Kubernetes"]}, "skill: 'Kubernetes'"),
        ({"phone": "+880-1999999999"}, "phone"),
        ({"links": ["https://gitlab.com/asha"]}, "link"),
        (
            {"facts": [{"id": "x", "label": "Shipit: deploy dashboard",
                        "text": "FastAPI service used by 30 teams."}]},
            "fact x",
        ),
    ],
)  # fmt: skip
def test_applicant_rejects_what_the_cv_does_not_say(
    tmp_path: Path, changes: dict[str, Any], problem: str
) -> None:
    with pytest.raises(ApplicantError, match="not found in the CV") as info:
        load_applicant(write_applicant(tmp_path, **changes))
    assert problem in str(info.value)


def test_applicant_file_errors(tmp_path: Path) -> None:
    with pytest.raises(ApplicantError, match="not found"):
        load_applicant(tmp_path / "missing.yaml")
    (tmp_path / "bad.yaml").write_text("a: [", encoding="utf-8")
    with pytest.raises(ApplicantError, match="invalid YAML"):
        load_applicant(tmp_path / "bad.yaml")
    with pytest.raises(ApplicantError, match="intro"):
        load_applicant(write_applicant(tmp_path, intro=""))
    fact = applicant_yaml()["facts"][0]
    with pytest.raises(ApplicantError, match="unique"):
        load_applicant(write_applicant(tmp_path, facts=[fact, fact]))
    with pytest.raises(ApplicantError, match="cannot read"):
        load_applicant(write_applicant(tmp_path, cv_pdf="nope.pdf"))
    (tmp_path / "blank.txt").write_text(" ", encoding="utf-8")
    with pytest.raises(ApplicantError, match="no text"):
        load_applicant(write_applicant(tmp_path, cv_text="blank.txt"))


# --- routes ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "address"),
    [
        ("Interested candidates: send your CV to Jobs@Acme.com.bd today.", "jobs@acme.com.bd"),
        ("Please apply via our portal. Questions: privacy@acme.com", None),
        ("Write to noreply@acme.com to apply", None),
        ("To request an accommodation to submit an application, contact ada@acme.com", None),
        ("Our office is great. hello@acme.com", None),
        ("Email your resume: hr@team.example.com", None),  # ignored domain (subdomain)
        (None, None),
    ],
)  # fmt: skip
def test_find_route(config: Config, text: str | None, address: str | None) -> None:
    route = find_route(text, config.apply.channel)
    assert route.address == address
    assert route.channel == ("email" if address else "portal")
    if address:
        assert route.evidence is not None
        assert address in route.evidence.lower()


# --- drafts ---------------------------------------------------------------------


def test_draft_quotes_only_cv_facts_chosen_for_the_job(
    config: Config, applicant: Applicant
) -> None:
    job = JobForDraft(
        title="Backend Engineer\n(Python)", company="Acme", required_skills=["fastapi", "SQL"],
        preferred_skills=["PostgreSQL", "Kubernetes"], primary_domain="software-engineering",
    )  # fmt: skip
    draft = render(job, applicant, config.apply.draft, SkillKeys(config.skills))
    assert draft.subject == "Application for Backend Engineer (Python) at Acme | Asha Rahman"
    assert draft.fact_ids == ("shipit", "pixel", "ledger")
    assert draft.skills == ("FastAPI", "PostgreSQL")
    assert "Dear Acme hiring team," in draft.body
    assert "includes FastAPI and PostgreSQL, which" in draft.body
    assert "Kubernetes" not in draft.body
    for fact in applicant.profile.facts:
        if fact.id in draft.fact_ids:
            assert f"{fact.label}: {fact.text}" in draft.body
    assert draft.body.rstrip().endswith("https://github.com/asha-dev")


def test_draft_without_company_or_skills(config: Config, applicant: Applicant) -> None:
    job = JobForDraft("Engineer", None, [], [], "computer-vision")
    draft = render(job, applicant, config.apply.draft, SkillKeys(config.skills))
    assert "Dear hiring team," in draft.body
    assert "position. I am" in draft.body
    assert "\n\n\n" not in draft.body
    assert draft.fact_ids[0] == "pixel"  # the domain decides
    assert "includes" not in draft.body


def test_facts_cover_projects_before_repeating_one(config: Config, applicant: Applicant) -> None:
    facts = [*applicant.profile.facts]
    extra = facts[1].model_copy(update={"id": "shipit2"})
    job = JobForDraft("Engineer", "Acme", ["fastapi", "postgresql"], [], None)
    settings = config.apply.draft.model_copy(update={"max_facts": 2})
    keys = SkillKeys(config.skills)
    chosen = choose_facts(job, [*facts, extra], settings, keys)
    assert [f.id for f in chosen] == ["shipit", "pixel"]  # not shipit2: the same project


def test_style_hash_changes_with_the_style(config: Config, applicant: Applicant) -> None:
    before = style_hash(config.apply.draft, applicant)
    other = config.apply.draft.model_copy(update={"subject": "Hi {name}"})
    assert style_hash(other, applicant) != before
    assert style_hash(config.apply.draft, applicant) == before


def test_style_placeholders_are_checked(config: Config) -> None:
    data = config.apply.draft.model_dump()
    with pytest.raises(ValueError, match="unknown placeholders"):
        type(config.apply.draft).model_validate({**data, "body": "{salary}"})
    with pytest.raises(ValueError, match=r"draft\.subject"):
        type(config.apply.draft).model_validate({**data, "subject": "{oops"})


# --- the database pipeline -----------------------------------------------------------


@pytest.fixture
async def db(repo_root: Path) -> AsyncIterator[SqliteBackend]:
    backend = SqliteBackend(":memory:")
    await apply_migrations(backend, repo_root / "migrations")
    await backend.execute(
        "INSERT INTO users (id, chat_id, locale) VALUES (?, ?, 'en'), (7, 7, 'en')", (OWNER, OWNER)
    )
    yield backend
    await backend.aclose()


def _facts(required: list[str]) -> str:
    base: dict[str, Any] = {
        "is_cse_role": True, "is_cse_role_evidence": "x", "primary_domain": "software-engineering",
        "secondary_domains": [], "normalized_title": "Backend Engineer", "seniority": "junior",
        "seniority_evidence": None, "min_years": 0, "max_years": 1, "years_evidence": None,
        "education": {"level": "unknown", "fields": [], "required": False},
        "education_evidence": None, "required_skills": required, "preferred_skills": [],
        "employment_type": "full_time", "work_mode": "remote", "country": None, "city": None,
        "remote_eligibility": "worldwide", "remote_eligibility_evidence": "anywhere",
        "timezone_requirement": None, "salary": None, "application_deadline": None,
        "deadline_evidence": None, "posted_date_in_text": None, "language_requirements": [],
        "red_flags": [], "summary": "APIs.",
    }  # fmt: skip
    return JobFacts.model_validate(base).model_dump_json()


async def add_match(
    db: SqliteBackend, job_id: int, score: float, *, jd: str = "Apply on our site.",
    user: int = OWNER, fingerprint: str | None = None, status: str = "open",
    feedback: str | None = None,
) -> None:  # fmt: skip
    stamp = "2026-12-05T00:00:00Z"
    await db.execute(
        "INSERT OR IGNORE INTO jobs (id, source, source_job_id, url, canonical_url, fingerprint,"
        " title, company, location_raw, posted_at_source, first_seen_at, last_seen_at, jd_text,"
        " status) VALUES (?1, 'bdjobs', ?1, ?2, ?2, ?3, 'Backend Engineer', 'Acme', 'Chattogram',"
        " 'api', ?4, ?4, ?5, ?6)",
        (job_id, f"https://jobs.test/{job_id}", fingerprint or f"fp{job_id}", stamp, jd, status),
    )
    await db.execute(
        "INSERT OR IGNORE INTO job_facts (job_id, facts_json, provider, model, prompt_version,"
        " input_hash, grounding_ok) VALUES (?1, ?2, 'groq', 'm', 'v', 'h', 1)",
        (job_id, _facts(["fastapi", "python"])),
    )
    result = await db.execute(
        "INSERT INTO matches (user_id, job_id, score, breakdown_json, explanation_json,"
        " gate_results_json, scorer_version) VALUES (?1, ?2, ?3, '{}', '{}', '{}', 'v')",
        (user, job_id, score),
    )
    if feedback:
        await db.execute(
            "INSERT INTO feedback (user_id, match_id, kind) VALUES (?1, ?2, ?3)",
            (user, result.last_row_id, feedback),
        )


async def statuses(db: SqliteBackend) -> dict[int, str]:
    rows = await db.query("SELECT job_id, status FROM applications")
    return {int(str(r["job_id"])): str(r["status"]) for r in rows}


async def test_drafting_picks_the_owners_new_good_open_matches(
    db: SqliteBackend, config: Config, applicant: Applicant
) -> None:
    email_jd = "To apply, send your CV to careers@acme.com.bd before Friday."
    await add_match(db, 1, 8.5, jd=email_jd)
    await add_match(db, 2, 7.5)
    await add_match(db, 3, 6.0)  # below min_score
    await add_match(db, 4, 9.0, status="expired")
    await add_match(db, 5, 9.0, feedback="hidden")
    await add_match(db, 6, 9.0, feedback="applied")
    await add_match(db, 7, 9.0, fingerprint="fp2")  # the same job as 2 on another board
    await add_match(db, 8, 9.5, user=7)  # someone else's match
    report = await draft_applications(db, config, applicant, NOW)
    assert await statuses(db) == {1: "queued", 7: "portal_ready"}
    assert report.counts == {"queued": 1, "portal_ready": 1}
    row = (await db.query("SELECT * FROM applications WHERE job_id = 1"))[0]
    assert row["to_address"] == "careers@acme.com.bd"
    assert json.loads(str(row["facts_json"]))["skills"] == ["FastAPI", "Python"]
    again = await draft_applications(db, config, applicant, NOW)
    assert not again.counts


async def test_unsent_drafts_are_restyled(
    db: SqliteBackend, config: Config, applicant: Applicant
) -> None:
    await add_match(db, 1, 8.0)
    await draft_applications(db, config, applicant, NOW)
    await db.execute("UPDATE applications SET style_hash = 'old', body = 'old'")
    report = await draft_applications(db, config, applicant, NOW)
    assert report.counts == {"restyled": 1}
    row = (await db.query("SELECT body, style_hash FROM applications"))[0]
    assert row["style_hash"] == style_hash(config.apply.draft, applicant)
    assert "Dear Acme hiring team" in str(row["body"])


class FakeMailer:
    def __init__(self, fail: Exception | None = None) -> None:
        self.sent: list[EmailMessage] = []
        self.fail = fail

    def send(self, message: EmailMessage, key: str) -> None:
        if self.fail:
            raise self.fail
        self.sent.append(message)


async def queue(db: SqliteBackend, config: Config, applicant: Applicant, n: int) -> str:
    for i in range(1, n + 1):
        await add_match(db, i, 8.0, jd=f"Send your CV to hr{i}@acme.com.bd")
    await draft_applications(db, config, applicant, NOW)
    return style_hash(config.apply.draft, applicant)


async def test_sending_is_paced(db: SqliteBackend, config: Config, applicant: Applicant) -> None:
    style = await queue(db, config, applicant, 3)
    mailer = FakeMailer()
    report = await send_queued(db, config, applicant, mailer, style, NOW, live=True)
    assert report.counts["sent"] == 1
    assert len(mailer.sent) == 1
    message = mailer.sent[0]
    assert message["To"] == "hr1@acme.com.bd"
    assert message["From"] == "Asha Rahman <asha.dev@example.net>"
    attachment = next(iter(message.iter_attachments()))
    assert attachment.get_filename() == "cv.pdf"
    # Too soon for another.
    soon_at = NOW + timedelta(minutes=5)
    soon = await send_queued(db, config, applicant, mailer, style, soon_at, live=True)
    assert soon.counts["sent"] == 0
    assert any("pacing" in line for line in soon.details)
    gap = timedelta(minutes=config.apply.sending.min_minutes_between_sends)
    later = await send_queued(db, config, applicant, mailer, style, NOW + gap, live=True)
    assert later.counts["sent"] == 1
    assert (await statuses(db)) == {1: "sent", 2: "sent", 3: "queued"}


async def test_daily_limit_and_cooldown(
    db: SqliteBackend, config: Config, applicant: Applicant
) -> None:
    style = await queue(db, config, applicant, 2)
    limit = config.apply.sending.max_sends_per_day
    for i in range(limit):
        await db.execute(
            "INSERT INTO jobs (id, source, source_job_id, url, canonical_url, fingerprint, title,"
            " posted_at_source, first_seen_at, last_seen_at) VALUES (?1, 'x', ?1, 'u', 'u', ?2,"
            " 't', 'api', 'n', 'n')",
            (100 + i, f"old{i}"),
        )
        await db.execute(
            "INSERT INTO applications (user_id, job_id, fingerprint, score, channel, to_address,"
            " apply_url, subject, body, facts_json, style_hash, status, created_at, updated_at,"
            " sent_at) VALUES (?1, ?2, ?3, 8, 'email', ?4, 'u', 's', 'b', '{}', 'x', 'sent',"
            " 'n', 'n', ?5)",
            (OWNER, 100 + i, f"old{i}", "hr2@acme.com.bd",
             (NOW - timedelta(hours=5, minutes=i)).strftime("%Y-%m-%dT%H:%M:%SZ")),
        )  # fmt: skip
    mailer = FakeMailer()
    report = await send_queued(db, config, applicant, mailer, style, NOW, live=True)
    assert report.counts["sent"] == 0
    assert any("daily limit" in line for line in report.details)
    tomorrow = NOW + timedelta(days=1)
    report = await send_queued(db, config, applicant, mailer, style, tomorrow, live=True)
    assert [m["To"] for m in mailer.sent] == ["hr1@acme.com.bd"]
    # hr2 had an application within the cooldown, so it is skipped, not sent.
    gap = timedelta(minutes=config.apply.sending.min_minutes_between_sends)
    report = await send_queued(db, config, applicant, mailer, style, tomorrow + gap, live=True)
    assert report.counts["skipped"] == 1
    assert len(mailer.sent) == 1
    assert (await statuses(db))[2] == "skipped"


async def test_failed_sends_retry_then_give_up(
    db: SqliteBackend, config: Config, applicant: Applicant
) -> None:
    style = await queue(db, config, applicant, 1)
    mailer = FakeMailer(fail=smtplib.SMTPAuthenticationError(535, b"no"))
    for attempt in range(1, config.apply.sending.max_attempts + 1):
        report = await send_queued(db, config, applicant, mailer, style, NOW, live=True)
        assert report.counts["failed"] == 1
        row = (await db.query("SELECT status, attempts, last_error FROM applications"))[0]
        assert row["attempts"] == attempt
    assert row["status"] == "failed"
    assert row["last_error"] == "SMTPAuthenticationError"


async def test_dry_run_writes_eml_and_changes_nothing(
    db: SqliteBackend, config: Config, applicant: Applicant, tmp_path: Path
) -> None:
    style = await queue(db, config, applicant, 2)
    mailer = OutboxMailer(tmp_path / "outbox")
    report = await send_queued(db, config, applicant, mailer, style, NOW, live=False)
    assert report.counts["dry_run"] == 1
    assert [p.name for p in mailer.written] == ["application-1.eml"]
    assert b"Subject: Application for Backend Engineer at Acme" in mailer.written[0].read_bytes()
    assert set((await statuses(db)).values()) == {"queued"}
    # Drafts in an unapproved style are never sent.
    other = await send_queued(db, config, applicant, mailer, "other", NOW, live=False)
    assert other.counts["waiting"] == 0


def test_message_headers_cannot_be_injected(applicant: Applicant) -> None:
    message = build_message(applicant, "a@b.co", "Hello", "Body")
    assert message["Reply-To"] == "asha.dev@example.net"
    with pytest.raises(ValueError, match="linefeed"):
        build_message(applicant, "a@b.co", "Hi\nBcc: x@y.z", "Body").as_bytes()


# --- trackers -------------------------------------------------------------------


COLUMNS = ["id", "status", "title", "apply_url"]


async def test_workbook_upserts_and_keeps_owner_columns(tmp_path: Path) -> None:
    book = WorkbookTracker(tmp_path / "t" / "applications.xlsx")
    await book.upsert(COLUMNS, [[1, "queued", "A", "https://x/1"], [2, "portal_ready", "B", ""]])
    wb = load_workbook(book.path)
    sheet = wb["Applications"]
    sheet.cell(row=2, column=5, value="my note")
    wb.save(book.path)
    await book.upsert(COLUMNS, [[1, "sent", "A", "https://x/1"], [3, "queued", "C", None]])
    sheet = load_workbook(book.path)["Applications"]
    rows = [[c.value for c in row] for row in sheet.iter_rows(min_row=1, max_col=5)]
    assert rows == [
        ["id", "status", "title", "apply_url", None],
        [1, "sent", "A", "https://x/1", "my note"],
        [2, "portal_ready", "B", None, None],
        [3, "queued", "C", None, None],
    ]
    assert sheet.cell(row=2, column=4).hyperlink is not None
    assert sheet.freeze_panes == "B2"


async def test_workbook_fills_a_formatted_template_from_the_top(tmp_path: Path) -> None:
    book = WorkbookTracker(tmp_path / "template.xlsx")
    await book.upsert(COLUMNS, [])
    wb = load_workbook(book.path)
    for r in range(2, 500):
        wb["Applications"].cell(row=r, column=6).number_format = "yyyy-mm-dd"
    wb.save(book.path)
    await book.upsert(COLUMNS, [[1, "sent", "A", None]])
    assert load_workbook(book.path)["Applications"].cell(row=2, column=1).value == 1


def _sheet(handler: Any) -> SheetTracker:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return SheetTracker("https://script.test/exec", "s3cret", _settings(), client)


def _settings() -> Any:
    from jobhunt.config.models import ApplyTracker

    return ApplyTracker(request_timeout_seconds=1, columns=["id"])


async def test_sheet_tracker_posts_rows_with_the_secret() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "updated": 1})

    tracker = _sheet(handler)
    await tracker.upsert(COLUMNS, [[1, "sent", "A", "u"]])
    await tracker.upsert(COLUMNS, [])
    await tracker.aclose()
    assert seen == [{"secret": "s3cret", "columns": COLUMNS, "rows": [[1, "sent", "A", "u"]]}]


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(200, json={"ok": False, "error": "bad secret"}), "bad secret"),
        (httpx.Response(500, text="oops"), "HTTP 500"),
        (httpx.Response(200, text="<html>"), "HTTP 200"),
    ],
)
async def test_sheet_tracker_errors(response: httpx.Response, message: str) -> None:
    tracker = _sheet(lambda _: response)
    with pytest.raises(TrackerError, match=message):
        await tracker.upsert(COLUMNS, [[1, "a", "b", "c"]])

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(TrackerError, match="unreachable"):
        await _sheet(down).upsert(COLUMNS, [[1, "a", "b", "c"]])


def test_sheet_tracker_from_env() -> None:
    assert SheetTracker.from_env({}, _settings()) is None
    with pytest.raises(TrackerError, match="SECRET"):
        SheetTracker.from_env({"APPLY_TRACKER_URL": "https://s.test"}, _settings())


# --- commands ------------------------------------------------------------------


async def approve(context: commands.Context) -> None:
    current = style_hash(context.config.apply.draft, context.applicant())
    await set_kv(context.db, commands.APPROVAL_KV_KEY, current, NOW)


@pytest.fixture
def ctx(db: SqliteBackend, config: Config, tmp_path: Path) -> tuple[commands.Context, list[str]]:
    lines: list[str] = []
    path = write_applicant(tmp_path)
    env = {"JOBHUNT_APPLICANT_FILE": str(path)}
    return commands.Context(db, config, env, lines.append, NOW), lines


async def test_nothing_happens_before_the_style_is_approved(
    ctx: tuple[commands.Context, list[str]], tmp_path: Path
) -> None:
    context, lines = ctx
    await add_match(context.db, 1, 8.0, jd="Send your CV to hr@acme.com.bd")  # type: ignore[arg-type]
    for call in (commands.draft(context), commands.send(context, False, tmp_path / "o")):
        with pytest.raises(commands.ApplyError, match="not approved"):
            await call
    await commands.style(context, None)
    assert "NOT approved" in lines[-2]
    current = lines[-1].rsplit(" ", 1)[1]
    with pytest.raises(commands.ApplyError, match="not wrong"):
        await commands.approve_style(context, "wrong")
    await commands.approve_style(context, current)
    lines.clear()
    await commands.style(context, 1)
    assert lines[0].startswith("Subject: Application for Backend Engineer at Acme")
    assert lines[-1].endswith("approved")


async def test_commands_end_to_end(ctx: tuple[commands.Context, list[str]], tmp_path: Path) -> None:
    context, lines = ctx
    db = context.db
    await approve(context)
    await add_match(db, 1, 8.0, jd="Send your CV to hr@acme.com.bd")  # type: ignore[arg-type]
    await add_match(db, 2, 9.0)  # type: ignore[arg-type]
    assert await commands.run(context, False, tmp_path / "book.xlsx", tmp_path / "outbox") == 0
    assert (tmp_path / "outbox" / "application-2.eml").is_file()
    assert any("dry run: wrote 1" in line for line in lines)
    assert any("not configured" in line for line in lines)
    assert load_workbook(tmp_path / "book.xlsx")["Applications"].max_row == 3
    lines.clear()
    await commands.portal(context, tmp_path / "portal")
    packet = (tmp_path / "portal" / "application-1.txt").read_text(encoding="utf-8")
    assert "Apply here: https://jobs.test/2" in packet
    assert "mark 1 submitted" in packet
    await commands.mark(context, 1, "submitted")
    with pytest.raises(commands.ApplyError):
        await commands.mark(context, 1, "submitted")
    lines.clear()
    await commands.list_applications(context, None)
    assert lines[-1] == "2 application(s)"
    await commands.show(context, 2)
    assert any("hr@acme.com.bd" in line for line in lines)
    with pytest.raises(commands.ApplyError):
        await commands.show(context, 99)
    with pytest.raises(commands.ApplyError, match="APPLY_SMTP_PASSWORD"):
        await commands.send(context, True, None)


async def test_sync_marks_rows_for_the_sheet(
    ctx: tuple[commands.Context, list[str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, lines = ctx
    db = context.db
    await approve(context)
    await add_match(db, 1, 8.0)  # type: ignore[arg-type]
    await commands.draft(context)
    posted: list[int] = []

    async def upsert(self: SheetTracker, columns: Any, rows: Any) -> None:
        posted.append(len(rows))

    monkeypatch.setattr(SheetTracker, "upsert", upsert)
    env = {**context.environ, "APPLY_TRACKER_URL": "https://s.test", "APPLY_TRACKER_SECRET": "x"}
    synced = commands.Context(db, context.config, env, lines.append, NOW)
    await commands.sync(synced, tmp_path / "b.xlsx", sheet=True)
    await commands.sync(synced, tmp_path / "b.xlsx", sheet=True)
    assert posted == [1, 0]


def test_cli_parses_apply_commands() -> None:
    parser = cli.build_parser()
    args = parser.parse_args(["apply", "send", "--live"])
    assert (args.command, args.apply_command, args.live) == ("apply", "send", True)
    args = parser.parse_args(["apply", "mark", "3", "submitted"])
    assert (args.id, args.status) == (3, "submitted")
    with pytest.raises(SystemExit):
        parser.parse_args(["apply", "mark", "3", "sent"])
