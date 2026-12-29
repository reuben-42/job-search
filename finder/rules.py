"""Decide whether a job fits: right place, right term, right level, right field."""
from __future__ import annotations

import re
from datetime import date
from urllib.parse import unquote, urlsplit

from .models import Job

PROVINCES = r"(?:ON|QC|BC|AB|MB|SK|NS|NB|NL|PE|PEI|YT|NT|NU)"
CANADA = re.compile(
    rf"\bcanada\b|,\s*{PROVINCES}\b|\bCAN\b|^(?:remote[ -]*)?(?:toronto|montr[eé]al|ottawa|calgary|edmonton|"
    r"mississauga|markham|winnipeg|qu[eé]bec(?: city)?|kitchener|burnaby)$", re.I)
US = re.compile(r",\s*(?:A[KLRZ]|C[AOT]|D[CE]|FL|GA|HI|I[ADLN]|K[SY]|LA|M[ADEINOST]|N[CDEHJMVY]|O[HKR]|PA|RI|"
                r"S[CD]|T[NX]|UT|V[AT]|W[AIVY])\b|\b(?:usa|united states|u\.s\.)|^(?:nyc|sf)$", re.I)
SEASON = re.compile(r"\b(summer|fall|autumn|winter|spring|été|ete|automne|hiver|january|may|september)\b", re.I)
SUMMER = {"summer", "été", "ete", "may"}
UNDERGRAD = re.compile(r"\b(bs|ba|bsc|bachelor'?s?|undergrad(uate)?)\b", re.I)
TOO_SENIOR = re.compile(
    r"\bph\.?\s?d\b|doctoral|post-?doc|\bmba\b|\bmaster'?s\b(?! data)|\bm\.?sc\b|new grad|"
    r"graduate (student|research|intern)|\bresiden(t|cy)\b|\bfellow(ship)?\b", re.I)


def in_canada(locations: list[str]) -> bool:
    return any(CANADA.search(l) for l in locations)


def place_ok(job: Job, include_us: bool) -> bool:
    return in_canada(job.locations) or (include_us and any(US.search(l) for l in job.locations))


def says_target_summer(text: str, year: int) -> bool:
    return bool(re.search(rf"\b(?:summer|may|june|[eé]t[eé])\b[^\d]{{0,12}}(?:\d{{1,2}}\W{{1,2}})?{year}\b|\b{year}\W{{1,3}}summer\b", text, re.I))


def term_ok(terms: list[str], text: str, year: int) -> bool:
    """True for the target summer, and when nothing says which term it is."""
    if says_target_summer(text, year):      # beats the list's label: some tag May starts as "Spring"
        return True
    if terms:
        return any(t.lower().startswith("summer") and str(year) in t for t in terms)
    years = set(re.findall(r"\b20[23]\d\b", text))
    if years and str(year) not in years:
        return False
    seasons = {s.lower() for s in SEASON.findall(text)}
    return not seasons or bool(seasons & SUMMER)


def level_ok(job: Job) -> bool:
    if job.degrees and not {"Bachelor's", "Associate's", "High School", "Certificate"} & set(job.degrees):
        return False
    return not TOO_SENIOR.search(job.title) or bool(UNDERGRAD.search(job.title))


def field_ok(title: str, cfg: dict) -> bool:
    def hit(pattern: str) -> bool:
        return bool(re.search(pattern.strip(), title, re.I))
    if not any(hit(p) for p in cfg["keep_titles"]):
        return False
    return not any(hit(p) for p in cfg["drop_titles"]) or hit(cfg["drop_unless"])


def link_words(url: str) -> str:
    return re.sub(r"[-_/+]+", " ", unquote(urlsplit(url).path))


def why_skip(job: Job, cfg: dict, today: date) -> str:
    """Empty string means keep it."""
    if not place_ok(job, cfg["include_us"]):
        return "not in Canada"
    if not term_ok(job.terms, f"{job.title} . {link_words(job.url)}", cfg["target_year"]):
        return "different term"
    if not level_ok(job):
        return "grad students or new grads"
    if not field_ok(job.title, cfg):
        return "different field"
    if job.posted and (today - job.posted).days > cfg["max_age_days"]:
        return "too old"
    return ""


def choose(jobs: list[Job], cfg: dict, known, today: date) -> tuple[list[Job], dict[str, int]]:
    """Pick the jobs worth adding. Lists disagree, so a job one list calls closed, grad-only or a
    different term isn't kept just because another list leaves that out."""
    from .match import Matcher
    closed, grad, other_term = (Matcher(cfg["company_aliases"]) for _ in range(3))
    reasons: dict[str, int] = {}

    def skip(why: str) -> None:
        reasons[why] = reasons.get(why, 0) + 1

    survivors = []
    for job in jobs:
        why = "closed" if job.closed else why_skip(job, cfg, today)
        if not why:
            survivors.append(job)
            continue
        if why != "closed":
            skip(why)
        book = {"closed": closed, "grad students or new grads": grad, "different term": other_term}.get(why)
        if book:
            book.add(job.company, job.title, job.url, places=job.locations)

    picked = []
    for job in survivors:
        args = (job.company, job.title, job.url, job.locations)
        sure_of_term = job.terms or says_target_summer(f"{job.title} . {link_words(job.url)}", cfg["target_year"])
        # Employers close a posting and repost it under the same number, so "closed" needs the same link.
        if closed.find(*args, how="url") or grad.find(*args, how="id") or (not sure_of_term and other_term.find(*args)):
            skip("another list says closed, grad-only or a different term")
        elif known.find(*args):
            skip("already in your tracker, or a repeat")
        else:
            known.add(job.company, job.title, job.url, places=job.locations)
            picked.append(job)
    return picked, reasons
