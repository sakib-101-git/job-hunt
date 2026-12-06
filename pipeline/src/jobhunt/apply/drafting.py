"""Draft applications for the owner's best matches and store them.

A match gets an application once per job fingerprint (the same job on two
boards is applied to once), when it scores at least selection.min_score, its
job is still open, and the owner hasn't hidden it or marked it applied in the
bot. Emails wait in `queued` for their paced send; portal applications are
`portal_ready` for the owner to submit.
"""

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from jobhunt.apply.applicant import Applicant
from jobhunt.apply.channel import find_route
from jobhunt.apply.draft import JobForDraft, SkillKeys, render, style_hash
from jobhunt.config import Config
from jobhunt.db import Database, Row, timestamp

_CANDIDATES = """
SELECT m.job_id, m.score, j.title, j.company, j.url, j.fingerprint, j.jd_text,
       f.facts_json, d.domain_slug
FROM matches m
JOIN jobs j ON j.id = m.job_id
LEFT JOIN job_facts f ON f.job_id = j.id
LEFT JOIN job_domains d ON d.job_id = j.id AND d.is_primary = 1
WHERE m.user_id = ? AND m.score >= ? AND j.status = 'open'
  AND NOT EXISTS (SELECT 1 FROM applications a
                  WHERE a.user_id = m.user_id AND a.fingerprint = j.fingerprint)
  AND NOT EXISTS (SELECT 1 FROM feedback fb
                  WHERE fb.match_id = m.id AND fb.kind IN ('hidden', 'applied'))
ORDER BY m.score DESC, m.id
LIMIT ?
"""

# Unsent drafts in an older style, rewritten in the current one.
_STALE = """
SELECT a.id, j.title, j.company, f.facts_json, d.domain_slug
FROM applications a
JOIN jobs j ON j.id = a.job_id
LEFT JOIN job_facts f ON f.job_id = j.id
LEFT JOIN job_domains d ON d.job_id = j.id AND d.is_primary = 1
WHERE a.user_id = ? AND a.status IN ('queued', 'portal_ready') AND a.style_hash != ?
"""

_INSERT = """
INSERT INTO applications (user_id, job_id, fingerprint, score, channel, to_address, evidence,
    apply_url, subject, body, facts_json, style_hash, status, created_at, updated_at)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (user_id, fingerprint) DO NOTHING
"""

_RESTYLE = """
UPDATE applications SET subject = ?, body = ?, facts_json = ?, style_hash = ?, updated_at = ?
WHERE id = ?
"""


@dataclass
class DraftReport:
    counts: Counter[str] = field(default_factory=Counter)
    application_ids: list[int] = field(default_factory=list)


def _job(row: Row) -> JobForDraft:
    facts = json.loads(str(row["facts_json"])) if row["facts_json"] else {}
    domain = row["domain_slug"]
    return JobForDraft(
        title=str(row["title"]),
        company=str(row["company"]) if row["company"] else None,
        required_skills=[str(s) for s in facts.get("required_skills", [])],
        preferred_skills=[str(s) for s in facts.get("preferred_skills", [])],
        primary_domain=str(domain) if domain else facts.get("primary_domain"),
    )


def _facts_json(fact_ids: tuple[str, ...], skills: tuple[str, ...]) -> str:
    return json.dumps({"facts": list(fact_ids), "skills": list(skills)})


async def draft_applications(
    db: Database, config: Config, applicant: Applicant, now: datetime
) -> DraftReport:
    """Draft new applications and restyle unsent ones; the caller has checked
    that the current style is approved."""
    settings = config.apply
    keys = SkillKeys(config.skills)
    user_id = applicant.profile.telegram_user_id
    current = style_hash(settings.draft, applicant)
    report = DraftReport()
    for row in await db.query(_STALE, (user_id, current)):
        draft = render(_job(row), applicant, settings.draft, keys)
        await db.execute(
            _RESTYLE,
            (draft.subject, draft.body, _facts_json(draft.fact_ids, draft.skills), current,
             timestamp(now), row["id"]),
        )  # fmt: skip
        report.counts["restyled"] += 1
    rows = await db.query(
        _CANDIDATES, (user_id, settings.selection.min_score, settings.selection.max_drafts_per_run)
    )
    seen: set[str] = set()
    stamp = timestamp(now)
    for row in rows:
        fingerprint = str(row["fingerprint"])
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        draft = render(_job(row), applicant, settings.draft, keys)
        route = find_route(str(row["jd_text"]) if row["jd_text"] else None, settings.channel)
        status = "queued" if route.channel == "email" else "portal_ready"
        result = await db.execute(
            _INSERT,
            (user_id, row["job_id"], fingerprint, row["score"], route.channel, route.address,
             route.evidence, row["url"], draft.subject, draft.body,
             _facts_json(draft.fact_ids, draft.skills), current, status, stamp, stamp),
        )  # fmt: skip
        if result.changes and result.last_row_id is not None:
            report.counts[status] += 1
            report.application_ids.append(result.last_row_id)
    return report
