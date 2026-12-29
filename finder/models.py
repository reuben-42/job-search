from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


@dataclass
class Job:
    company: str
    title: str
    url: str
    locations: list[str] = field(default_factory=list)
    posted: date | None = None
    terms: list[str] = field(default_factory=list)     # terms the list states, e.g. "Summer 2027"
    degrees: list[str] = field(default_factory=list)
    pay: str = ""
    found_in: str = ""
    closed: bool = False


@dataclass
class Details:
    """What we could read from the posting itself."""

    title: str = ""
    company: str = ""
    location: str = ""
    deadline: date | None = None
    posted: date | None = None
    pay: str = ""
    term: str = ""
    work_mode: str = ""
    job_id: str = ""
    about: str = ""
    responsibilities: str = ""
    basic: str = ""
    preferred: str = ""
    skills: str = ""
    documents: list[str] = field(default_factory=list)
    full_text: str = ""
    notes: list[str] = field(default_factory=list)
