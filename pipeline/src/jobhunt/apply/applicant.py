"""The applicant: the owner's details and the CV facts an application may use.

They live in a private YAML file that is never committed (JOBHUNT_APPLICANT_FILE,
default private/applicant.yaml). Loading checks every fact against the text of
the CV itself: a label, fact, skill or contact detail that the CV doesn't
contain stops the pipeline, so an application can only repeat what the CV says.
The intro sentence is the one piece of free text, and it is part of the style
the owner approves.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from jobhunt.cv.parse import pdf_text
from jobhunt.extract.grounding import normalize

APPLICANT_ENV = "JOBHUNT_APPLICANT_FILE"
DEFAULT_PATH = Path("private") / "applicant.yaml"
# Pages of the CV read for grounding.
MAX_CV_PAGES = 10

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ApplicantError(Exception):
    """The applicant file is missing, invalid, or says something the CV doesn't."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CvFact(_Strict):
    id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+([_-][a-z0-9]+)*$")]
    label: Text  # what the fact is about, as the CV names it ("JobHunt: AI job-matching ...")
    text: Text  # one statement copied from the CV
    skills: list[Text] = []  # skills the fact shows, as the CV writes them
    domains: list[Text] = []  # taxonomy domain slugs the fact is relevant to


class ApplicantFile(_Strict):
    telegram_user_id: int = Field(gt=0)  # whose matches get applications
    name: Text
    email: Annotated[str, StringConstraints(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]
    phone: Text | None = None
    links: list[Text] = []
    cv_pdf: Path  # attached to every email; relative to the applicant file
    cv_text: Path | None = None  # optional text copy of the CV used for grounding
    intro: Text
    skills: list[Text] = Field(min_length=1)
    facts: list[CvFact] = Field(min_length=1)


@dataclass(frozen=True)
class Applicant:
    profile: ApplicantFile
    cv_pdf: Path
    cv_bytes: bytes

    @property
    def signature(self) -> str:
        p = self.profile
        return "\n".join([p.name, p.email, *([p.phone] if p.phone else []), *p.links])


def applicant_path(root: Path, environ: Mapping[str, str]) -> Path:
    if override := environ.get(APPLICANT_ENV):
        return Path(override)
    return root / DEFAULT_PATH


def _plain_link(link: str) -> str:
    for prefix in ("https://", "http://", "www."):
        link = link.removeprefix(prefix)
    return link.rstrip("/")


def ungrounded(profile: ApplicantFile, cv_text: str) -> list[str]:
    """What the applicant file says that the CV text doesn't contain."""
    cv = normalize(cv_text)
    checks: list[tuple[str, str]] = [("name", profile.name), ("email", profile.email)]
    if profile.phone:
        checks.append(("phone", profile.phone))
    checks += [("link", _plain_link(link)) for link in profile.links]
    checks += [("skill", skill) for skill in profile.skills]
    for fact in profile.facts:
        checks += [(f"fact {fact.id} label", fact.label), (f"fact {fact.id}", fact.text)]
        checks += [(f"fact {fact.id} skill", skill) for skill in fact.skills]
    return [f"{what}: {value!r}" for what, value in checks if normalize(value) not in cv]


def load_applicant(path: Path) -> Applicant:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ApplicantError(f"{path}: not found (see config/applicant.example.yaml)") from exc
    except yaml.YAMLError as exc:
        raise ApplicantError(f"{path}: invalid YAML: {exc}") from exc
    try:
        profile = ApplicantFile.model_validate(data)
    except ValidationError as exc:
        raise ApplicantError(f"{path}: {exc}") from exc
    ids = [fact.id for fact in profile.facts]
    if len(set(ids)) != len(ids):
        raise ApplicantError(f"{path}: fact ids must be unique")
    cv_pdf = path.parent / profile.cv_pdf
    try:
        cv_bytes = cv_pdf.read_bytes()
        if profile.cv_text is not None:
            text = (path.parent / profile.cv_text).read_text(encoding="utf-8")
        else:
            text = pdf_text(cv_bytes, MAX_CV_PAGES)
    except OSError as exc:
        raise ApplicantError(f"{path}: cannot read the CV: {exc}") from exc
    if not text.strip():
        raise ApplicantError(f"{path}: no text could be read from {cv_pdf}; set cv_text")
    if problems := ungrounded(profile, text):
        raise ApplicantError(
            f"{path}: not found in the CV, copy it exactly: " + "; ".join(problems)
        )
    return Applicant(profile, cv_pdf, cv_bytes)
