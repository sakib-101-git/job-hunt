"""How to apply to a job: by email, when the posting names an address to send
the CV to, or on the job's page (a portal) otherwise."""

import re
from dataclasses import dataclass
from typing import Literal

from jobhunt.config.models import ApplyChannel

Channel = Literal["email", "portal"]

# Deliberately plain: an address in running text, without quoting or comments.
_EMAIL = re.compile(r"(?<![\w.+-])([A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})(?![\w-])")
_WORD = re.compile(r"[\w-]+|résumé", re.IGNORECASE)


@dataclass(frozen=True)
class Route:
    channel: Channel
    address: str | None  # the address to email, for the email channel
    evidence: str | None  # the posting text around the address


def find_route(text: str | None, settings: ApplyChannel) -> Route:
    """The first address in `text` that has an apply word near it, no exclude
    word just before it, and isn't on an ignore list; a portal route when there
    is none."""
    words = {w.casefold() for w in settings.apply_words}
    excluded = {w.casefold() for w in settings.exclude_words}
    ignored_local = {p.casefold() for p in settings.ignored_local_parts}
    ignored_domains = {d.casefold() for d in settings.ignored_domains}
    for found in _EMAIL.finditer(text or ""):
        address = found.group(1).rstrip(".").casefold()
        local, _, domain = address.partition("@")
        if local in ignored_local or domain in ignored_domains:
            continue
        if any(domain.endswith(f".{d}") for d in ignored_domains):
            continue
        start = max(0, found.start() - settings.window_chars)
        window = (text or "")[start : found.end() + settings.window_chars]
        before = (text or "")[start : found.start()]
        if excluded & {w.casefold() for w in _WORD.findall(before)}:
            continue
        if words & {w.casefold() for w in _WORD.findall(window)}:
            return Route("email", address, " ".join(window.split()))
    return Route("portal", None, None)
