"""Recognise the same job when lists, job boards and your tracker describe it differently."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, unquote, urlsplit

ID_PARAMS = ("gh_jid", "jobid", "job_id", "jid", "career_job_req_id", "opportunityid", "requisitionid", "req", "id", "pid")
TRACKING = re.compile(r"(utm_.*|ref|referrer|source|src|gh_src|embed|lever-.*|ats|mobile|needsredirect|iis|iisn|trk|"
                      r"locale|lang|feedid|jobpipeline|codes|_ats|in_iframe)$", re.I)
COMPANY_FILLER = {"inc", "ltd", "limited", "corp", "corporation", "co", "company", "group", "canada", "the", "llc", "ulc"}
TITLE_FILLER = set(
    "intern interns internship internships co op coop student students stage stagiaire summer fall winter spring "
    "month months term work program programme opportunity opportunities team the a an of and or for in at to with "
    "january may june august september december pey".split())
SAME_WORD = {"engineering": "engineer", "development": "developer", "analytics": "analyst", "analysis": "analyst",
             "ml": "machinelearning", "jr": "junior", "sr": "senior", "swe": "softwareengineer", "sde": "softwareengineer"}


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def company_key(name: str, aliases: dict[str, str]) -> str:
    name = fold(name)
    for full, short in aliases.items():
        if fold(full) in name:
            name = fold(short)
            break
    words = [w for w in re.findall(r"[a-z0-9]+", name) if w not in COMPANY_FILLER]
    return " ".join(words) or name.strip()


def title_words(title: str) -> frozenset[str]:
    t = fold(title).replace("machine learning", "ml").replace("artificial intelligence", "ai")
    t = re.sub(r"full[- ]stack", "fullstack", t)
    words = [w for w in re.findall(r"[a-z0-9+#]+", t) if w not in TITLE_FILLER and not w.isdigit()]
    return frozenset(SAME_WORD.get(w, w) for w in words)


def clean_url(url: str) -> str:
    """One spelling per posting: no tracking parameters, language prefix or /apply ending."""
    s = urlsplit(url.strip())
    host = s.netloc.lower().removeprefix("www.").replace("job-boards.greenhouse", "boards.greenhouse")
    path = unquote(s.path).rstrip("/")
    path = re.sub(r"/(apply|application|login)$", "", path, flags=re.I)
    if "myworkdayjobs.com" in host:
        path = re.sub(r"^/[a-z]{2}-[a-z]{2}(?=/)", "", path, flags=re.I).lower()
    keep = sorted((k.lower(), v) for k, v in parse_qsl(s.query) if not TRACKING.match(k))
    # Elsewhere capitals can matter, as in short links.
    return f"{host}{path}" + ("?" + "&".join(f"{k}={v}" for k, v in keep) if keep else "")


def job_id(url: str) -> str:
    """The employer's own job number, when the link carries one."""
    if not url:
        return ""
    s = urlsplit(url)
    path = unquote(s.path).rstrip("/")
    if "myworkdayjobs.com" in s.netloc:
        m = re.search(r"_([A-Za-z]{0,5}[-_]?\d{3,})(?:-\d{1,2})?$", path)
        return m[1].upper() if m else ""
    query = {k.lower(): v for k, v in parse_qsl(s.query)}
    for p in ID_PARAMS:
        if re.fullmatch(r"[A-Za-z]{0,5}-?\d{4,}", query.get(p, "")):
            return query[p].upper()
    parts = [p for p in path.split("/") if p]
    for p in reversed(parts):
        if re.fullmatch(r"[A-Za-z]{0,5}-?\d{4,}", p):
            return p.upper()
        if re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", p, re.I):
            return p.lower()
    return ""


def _id_norm(i: str) -> str:
    i = i.strip()
    if re.fullmatch(r"[A-Za-z]{0,5}[-_]?\d{3,}-\d", i):       # Workday re-posts end in -1, -2
        i = i[:-2]
    return re.sub(r"[^A-Za-z0-9]", "", i).upper()


def _shape(i: str) -> tuple[str, int]:
    return re.sub(r"\d", "", i) if len(i) < 25 else "uuid", len(i)


def cities(places: list[str]) -> set[str]:
    out = set()
    for p in places:
        for part in re.split(r"[;|/]|\bor\b", fold(p)):
            city = re.sub(r"\(.*?\)|remote|hybrid|\bin\b|\boffice\b", "", part).split(",")[0].strip(" -")
            if city and city not in ("canada", "ontario", "can"):
                out.add(city)
    return out


@dataclass
class Known:
    company: str
    title: str
    words: frozenset[str]
    url: str
    id: str
    cities: set[str] = field(default_factory=set)
    label: str = ""


class Matcher:
    def __init__(self, aliases: dict[str, str]):
        self.aliases = aliases
        self.urls: set[str] = set()
        self.by_company: dict[str, list[Known]] = {}

    def add(self, company: str, title: str, url: str = "", jid: str = "", places: list[str] | None = None,
            label: str = "") -> None:
        k = Known(company_key(company, self.aliases), title, title_words(title), clean_url(url) if url else "",
                  _id_norm(jid or job_id(url)), cities(places or []), label)
        if k.url:
            self.urls.add(k.url)
        self.by_company.setdefault(k.company, []).append(k)

    def find(self, company: str, title: str, url: str, places: list[str], how: str = "any") -> bool:
        """how: "url" trusts only the same link, "id" also the employer's job number, "any" also look-alike titles."""
        if clean_url(url) in self.urls:
            return True
        if how == "url":
            return False
        jid, words, where = _id_norm(job_id(url)), title_words(title), cities(places)
        for k in self.by_company.get(company_key(company, self.aliases), []):
            if jid and k.id:
                if jid == k.id:
                    return True
                if _shape(jid) == _shape(k.id):
                    continue            # two different job numbers from the same system
            if how == "any" and words == k.words and (not where or not k.cities or where & k.cities):
                return True
        return False

    def probably_have(self, company: str, title: str) -> bool:
        """Looser check, for links we can't open to compare properly."""
        words = title_words(title)
        return any(words and k.words and len(words & k.words) / len(words | k.words) >= 0.7
                   for k in self.by_company.get(company_key(company, self.aliases), []))

    def similar_applied(self, company: str, title: str) -> str:
        """A close but not identical job you already applied to, worth a second look."""
        words = title_words(title)
        best, score = "", 0.0
        for k in self.by_company.get(company_key(company, self.aliases), []):
            if k.label != "applied" or not words or not k.words:
                continue
            s = len(words & k.words) / len(words | k.words)
            if s >= 0.5 and s > score:
                best, score = k.title, s
        return best
