"""Write an application from the applicant's CV facts, in the approved style.

Nothing is generated: the text is the style's templates (config/apply.yaml),
the applicant's approved intro and signature, the job's title and company, and
CV facts and skills copied verbatim (applicant.py checks them against the CV).
Tailoring is choosing: the facts whose skills and domains fit the job best,
and the CV skills the job asks for.
"""

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass

from jobhunt.apply.applicant import Applicant, CvFact
from jobhunt.config.models import ApplyDraft, Skills
from jobhunt.extract.grounding import normalize


@dataclass(frozen=True)
class JobForDraft:
    title: str
    company: str | None
    required_skills: Sequence[str]
    preferred_skills: Sequence[str]
    primary_domain: str | None


@dataclass(frozen=True)
class Draft:
    subject: str
    body: str
    fact_ids: tuple[str, ...]
    skills: tuple[str, ...]


def _one_line(text: str | None) -> str:
    return " ".join((text or "").split())


class SkillKeys:
    """One comparable key per skill: the skills.yaml id when the skill is known
    (by id or any spelling), else the normalized text."""

    def __init__(self, skills: Skills) -> None:
        self._ids = {skill.id for skill in skills.all_skills}
        self._spellings = {
            normalize(spelling): skill.id
            for skill in skills.all_skills
            for spelling in skill.spellings
        }

    def key(self, skill: str) -> str:
        if skill in self._ids:
            return skill
        folded = normalize(skill)
        return self._spellings.get(folded, folded)


def style_hash(settings: ApplyDraft, applicant: Applicant) -> str:
    """Identifies the approved style: the templates, the intro and the signature."""
    style = {
        "templates": settings.model_dump(
            include={
                "subject", "greeting_company", "greeting_generic", "at_company",
                "skills_sentence", "fact_line", "body",
            }
        ),
        "intro": applicant.profile.intro,
        "signature": applicant.signature,
    }  # fmt: skip
    return hashlib.sha256(json.dumps(style, sort_keys=True).encode()).hexdigest()[:16]


def choose_facts(
    job: JobForDraft, facts: Sequence[CvFact], settings: ApplyDraft, keys: SkillKeys
) -> list[CvFact]:
    """The `max_facts` facts that fit the job best, one per label (project)
    before a second from the same one; the file's order breaks ties."""
    required = {keys.key(s) for s in job.required_skills}
    preferred = {keys.key(s) for s in job.preferred_skills} - required

    def points(fact: CvFact) -> int:
        mine = {keys.key(s) for s in fact.skills}
        domain = job.primary_domain is not None and job.primary_domain in fact.domains
        return (
            settings.required_skill_points * len(mine & required)
            + settings.preferred_skill_points * len(mine & preferred)
            + (settings.domain_points if domain else 0)
        )

    ranked = [f for _, f in sorted(enumerate(facts), key=lambda i: (-points(i[1]), i[0]))]
    # One fact per project first, so the letter shows breadth; then the rest.
    chosen: list[CvFact] = []
    for fact in ranked:
        if fact.label not in {c.label for c in chosen}:
            chosen.append(fact)
    chosen += [fact for fact in ranked if fact not in chosen]
    picked = chosen[: settings.max_facts]
    return sorted(picked, key=ranked.index)


def matching_skills(
    job: JobForDraft, cv_skills: Sequence[str], settings: ApplyDraft, keys: SkillKeys
) -> list[str]:
    """CV skills (as the CV writes them) the job lists, required ones first."""
    wanted = [keys.key(s) for s in [*job.required_skills, *job.preferred_skills]]
    order = {key: i for i, key in reversed(list(enumerate(wanted)))}
    mine = [(order[keys.key(s)], s) for s in cv_skills if keys.key(s) in order]
    unique: dict[int, str] = {}
    for rank, skill in sorted(mine):
        unique.setdefault(rank, skill)
    return list(unique.values())[: settings.max_skills]


def _join(items: Sequence[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return f"{', '.join(items[:-1])} and {items[-1]}"


def render(job: JobForDraft, applicant: Applicant, settings: ApplyDraft, keys: SkillKeys) -> Draft:
    profile = applicant.profile
    title = _one_line(job.title)
    company = _one_line(job.company)
    facts = choose_facts(job, profile.facts, settings, keys)
    skills = matching_skills(job, profile.skills, settings, keys)
    at_company = settings.at_company.format(company=company) if company else ""
    greeting = (
        settings.greeting_company.format(company=company) if company else settings.greeting_generic
    )
    skills_sentence = settings.skills_sentence.format(skills=_join(skills)) if skills else ""
    lines = "\n".join(settings.fact_line.format(label=f.label, text=f.text) for f in facts)
    values = {
        "title": title,
        "company": company,
        "name": profile.name,
        "greeting": greeting,
        "at_company": at_company,
        "intro": profile.intro,
        "skills_sentence": skills_sentence,
        "facts": lines,
        "signature": applicant.signature,
    }
    body = settings.body.format(**values)
    # An empty skills sentence leaves a blank paragraph behind.
    while "\n\n\n" in body:
        body = body.replace("\n\n\n", "\n\n")
    return Draft(
        subject=_one_line(settings.subject.format(**values)),
        body=body.strip() + "\n",
        fact_ids=tuple(f.id for f in facts),
        skills=tuple(skills),
    )
