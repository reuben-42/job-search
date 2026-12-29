"""Read and add rows in the Applications table. Never deletes, and never overwrites something you typed."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date

import requests

from .models import Details, Job

API = "https://api.notion.com/v1"
NEW_STATUS = "Found"
PIECE = 1900                    # Notion allows 2000 characters per piece of text
NEEDED = {"Role": "title", "Company": "rich_text", "Status": "status", "Deadline": "date", "Date posted": "date",
          "Posting link": "url", "About the role": "rich_text", "Responsibilities": "rich_text",
          "Basic qualifications": "rich_text", "Preferred qualifications": "rich_text", "Skills and tools": "rich_text",
          "Pay": "rich_text", "Term": "rich_text", "Location": "rich_text", "Work mode": "select",
          "Required documents": "multi_select", "Job ID": "rich_text", "Source": "select", "Notes": "rich_text",
          "OA due": "date", "Online assessment": "select"}


class NotionError(Exception):
    pass


@dataclass
class Row:
    id: str
    link: str
    values: dict = field(default_factory=dict)

    def __getitem__(self, name: str):
        return self.values.get(name) or ""


def _read(p: dict):
    kind = p["type"]
    v = p.get(kind)
    if kind in ("title", "rich_text"):
        return "".join(t.get("plain_text", "") for t in v or [])
    if kind in ("select", "status"):
        return (v or {}).get("name", "")
    if kind == "multi_select":
        return [o["name"] for o in v or []]
    if kind == "date":
        return (v or {}).get("start", "")
    return v


def pieces(text: str, limit: int = 2) -> list[dict]:
    text = text.strip()
    if len(text) > PIECE * limit:
        text = text[: PIECE * limit - 30].rsplit("\n", 1)[0].rstrip() + "\n(more in the page below)"
    return [{"type": "text", "text": {"content": text[i:i + PIECE]}} for i in range(0, len(text), PIECE)]


def to_properties(job: Job | None, d: Details | None, source: str = "") -> dict:
    """Notion property values, leaving out anything we don't know."""
    d = d or Details()
    text = {
        "Company": (job.company if job else "") or d.company,
        "Location": ("; ".join(job.locations) if job else "") or d.location,
        "Pay": d.pay or (job.pay if job else ""),
        "Term": ", ".join(job.terms) if job and job.terms and not d.term else d.term,
        "About the role": d.about, "Responsibilities": d.responsibilities,
        "Basic qualifications": d.basic, "Preferred qualifications": d.preferred,
        "Skills and tools": d.skills, "Job ID": d.job_id, "Notes": " ".join(d.notes),
    }
    props = {k: {"rich_text": pieces(v)} for k, v in text.items() if v and v.strip()}
    if title := (d.title or (job.title if job else "")):
        props["Role"] = {"title": pieces(title, 1)}
    if d.deadline:
        props["Deadline"] = {"date": {"start": d.deadline.isoformat()}}
    if posted := ((job.posted if job else None) or d.posted):
        props["Date posted"] = {"date": {"start": posted.isoformat()}}
    if d.work_mode:
        props["Work mode"] = {"select": {"name": d.work_mode}}
    if d.documents:
        props["Required documents"] = {"multi_select": [{"name": n} for n in d.documents]}
    if source:
        props["Source"] = {"select": {"name": source}}
    if job:
        props["Posting link"] = {"url": job.url[:2000]}
    return props


def posting_blocks(d: Details) -> list[dict]:
    """The full posting, saved because links expire."""
    if not d.full_text:
        return []
    blocks = [{"type": "heading_2", "heading_2": {"rich_text": pieces("Full posting (saved copy)")}}]
    chunk = ""
    chunks = []
    for line in d.full_text.splitlines():
        for part in (line[i:i + PIECE] for i in range(0, len(line), PIECE)):
            if len(chunk) + len(part) + 1 > PIECE:
                chunks.append(chunk)
                chunk = ""
            chunk += part + "\n"
    chunks.append(chunk)
    return blocks + [{"type": "paragraph", "paragraph": {"rich_text": pieces(c)}} for c in chunks[:40] if c.strip()]


class Notion:
    def __init__(self, token: str, database_id: str, session=None, sleep=time.sleep):
        self.http = session or requests.Session()
        self.http.headers.update({"Authorization": f"Bearer {token}", "Notion-Version": "2025-09-03"})
        self.database_id, self.sleep = database_id, sleep
        self.source_id = ""

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        for attempt in range(5):
            try:
                resp = self.http.request(method, API + path, json=body, timeout=60)
            except requests.RequestException as exc:
                # A create that timed out may still have worked, so repeating it could add the row twice.
                if method == "POST" and path == "/pages" or attempt == 4:
                    raise NotionError(f"couldn't reach Notion: {type(exc).__name__}") from None
                self.sleep(2 ** attempt)
                continue
            if resp.status_code == 429 or resp.status_code in (502, 503, 504) and not (method == "POST" and path == "/pages"):
                self.sleep(float(resp.headers.get("Retry-After") or 2 ** attempt))
                continue
            if resp.status_code >= 400:
                try:
                    message = resp.json().get("message", "")
                except ValueError:
                    message = ""
                hint = {401: " (check the NOTION_TOKEN secret)",
                        404: " (is the integration connected to your Job Tracker page?)"}.get(resp.status_code, "")
                raise NotionError(f"Notion said {resp.status_code}: {message}{hint}")
            self.sleep(0.35)            # Notion allows about 3 requests a second
            return resp.json()
        raise NotionError("Notion kept asking us to slow down")

    def open(self) -> None:
        """Find the table and check it still has the columns we write to."""
        self.source_id = self.call("GET", f"/databases/{self.database_id}")["data_sources"][0]["id"]
        have = self.call("GET", f"/data_sources/{self.source_id}")["properties"]
        wrong = [n for n, kind in NEEDED.items() if have.get(n, {}).get("type") != kind]
        if wrong:
            raise NotionError("these columns were renamed, removed or changed type: " + ", ".join(wrong))
        if NEW_STATUS not in [o["name"] for o in have["Status"]["status"]["options"]]:
            raise NotionError(f'the Status column needs a "{NEW_STATUS}" option')

    def rows(self) -> list[Row]:
        out, cursor = [], None
        while True:
            body = {"page_size": 100, **({"start_cursor": cursor} if cursor else {})}
            page = self.call("POST", f"/data_sources/{self.source_id}/query", body)
            for r in page["results"]:
                out.append(Row(r["id"], r.get("url", ""), {k: _read(v) for k, v in r["properties"].items() if k in NEEDED}))
            cursor = page.get("next_cursor")
            if not page.get("has_more"):
                return out

    def add(self, job: Job, d: Details | None) -> Row:
        props = to_properties(job, d, "GitHub repo")
        props["Status"] = {"status": {"name": NEW_STATUS}}
        page = self.call("POST", "/pages", {
            "parent": {"type": "data_source_id", "data_source_id": self.source_id},
            "properties": props, "children": posting_blocks(d) if d else []})
        return Row(page["id"], page.get("url", ""))

    def fill_blanks(self, row: Row, d: Details) -> list[str]:
        new = {k: v for k, v in to_properties(None, d).items() if not row[k]}
        if new:
            self.call("PATCH", f"/pages/{row.id}", {"properties": new})
            if d.full_text and ("About the role" in new or "Responsibilities" in new):
                self.call("PATCH", f"/blocks/{row.id}/children", {"children": posting_blocks(d)})
        return list(new)
