"""Read the public GitHub internship lists into Job objects."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from bs4 import BeautifulSoup

from .models import Job

COLUMNS = {
    "company": "company", "role": "title", "position": "title", "location": "location",
    "apply": "link", "posting": "link", "application": "link", "link": "link",
    "date posted": "posted", "age": "posted", "posted": "posted", "salary": "pay",
}
MD_LINK = re.compile(r"(?<!!)\[(?:!\[[^\]]*\]\([^)]*\)|[^\]]*)\]\((https?://[^)\s]+)\)")
MD_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")


def read_json(items: list[dict], list_name: str, year: int) -> list[Job]:
    jobs = []
    for it in items:
        if not it.get("is_visible", True):
            continue
        terms = [t for t in it.get("terms") or [] if t and t != "N/A"]
        if not terms and it.get("season"):
            terms = [f"{it['season']} {year}"]
        stamp = it.get("date_posted")
        jobs.append(Job(
            company=(it.get("company_name") or "").strip(),
            title=(it.get("title") or "").strip(),
            url=(it.get("url") or "").strip(),
            locations=[l for l in it.get("locations") or [] if l],
            posted=datetime.fromtimestamp(stamp, timezone.utc).date() if stamp else None,
            terms=terms,
            degrees=it.get("degrees") or [],
            found_in=list_name,
            closed=not it.get("active"),
        ))
    return [j for j in jobs if j.company and j.title and j.url.startswith("http")]


def _posted(text: str, today: date) -> date | None:
    text = text.strip()
    if m := re.fullmatch(r"(\d+)\s*(h|d|w|mo)", text):
        return today - timedelta(days=int(m[1]) * {"h": 0, "d": 1, "w": 7, "mo": 30}[m[2]])
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def _plain(cell: str) -> str:
    cell = MD_IMAGE.sub("", cell)
    cell = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cell)
    return re.sub(r"\s+", " ", BeautifulSoup(cell, "html.parser").get_text(" ")).replace("**", "").strip()


def _link(cell: str) -> str:
    if m := MD_LINK.search(cell):
        return m[1]
    a = BeautifulSoup(cell, "html.parser").find("a", href=True)
    return a["href"] if a else ""


def read_table(markdown: str, list_name: str, today: date) -> list[Job]:
    jobs: list[Job] = []
    columns: dict[str, int] | None = None
    company = ""
    for line in markdown.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            if line:                    # any other text ends the table
                columns = None
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip("|"))]
        names = [COLUMNS.get(_plain(c).lower()) for c in cells]
        if "company" in names and "title" in names:
            columns, company = {n: i for i, n in enumerate(names) if n}, ""
            continue
        if columns is None or set(line) <= set("|:- "):
            continue

        def cell(name: str) -> str:
            i = columns.get(name)
            return cells[i] if i is not None and i < len(cells) else ""

        named = _plain(cell("company"))
        company = company if named in ("", "↳") else named
        url = _link(cell("link"))
        title = re.sub(r"^I (?=[A-Z])", "", _plain(cell("title")))      # stray "I " in one list
        if not (company and title and url.startswith("http")):          # closed rows have no link
            continue
        jobs.append(Job(
            company=company, title=title, url=url,
            locations=[l.strip() for l in re.split(r";| / ", _plain(cell("location"))) if l.strip()],
            posted=_posted(_plain(cell("posted")), today),
            pay=_plain(cell("pay")), found_in=list_name,
        ))
    return jobs


def read_all(cfg: dict, fetch, today: date) -> tuple[list[Job], list[str]]:
    """Returns (jobs, names of the lists that couldn't be read)."""
    jobs: list[Job] = []
    failed: list[str] = []
    for src in cfg["lists"]:
        if src.get("us_only") and not cfg["include_us"]:
            continue
        try:
            resp = fetch(src["url"])
            found = (read_json(resp.json(), src["name"], cfg["target_year"]) if src["type"] == "json"
                     else read_table(resp.text, src["name"], today))
            if not found:
                raise ValueError("the list came back empty; its layout may have changed")
            print(f"  {src['name']}: {sum(not j.closed for j in found)} open jobs")
            jobs += found
        except Exception as exc:                    # one broken list must not stop the others
            print(f"  {src['name']}: FAILED ({exc})")
            failed.append(src["name"])
    return jobs, failed
