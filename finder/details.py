"""Open a posting and pull out the parts worth keeping before the link expires."""
from __future__ import annotations

import html
import json
import re
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs, quote, unquote, urlsplit

from bs4 import BeautifulSoup

from .match import job_id
from .models import Details

# ---------------------------------------------------------------- splitting a description into parts
# Order matters: the first match wins.
HEADINGS = [
    ("preferred", r"nice[- ]to[- ]have|preferred|bonus|asset|great to have|stand out|good to have|extra credit|plus(es)?$|atouts?"),
    ("skip", r"^about (?!the |this |you\b)|apply (today|now)|waiting for|in hiring|hiring process|working conditions|additional (information|job)|"
             r"what'?s in it for you|benefits|perks|compensation|salary|pay (type|range)|about us|equal opportunit|diversity|"
             r"accommodat|inclusi|address|job (family|type|summary details)|how to apply|application (process|deadline)|"
             r"fine print|total rewards|our purpose|our promise|privacy|disclaimer|work hours|city|country|platform|posted|note$|our (values|commitment)|land acknowledg"),
    ("basic", r"qualification|requirement|must[- ]have|what you('ll)? (bring|need)|what do you need|who you are|need to see|"
              r"skills|experience|looking for|talk about you|ideal candidate|about you|proficiency|you have|education|"
              r"exigences|profil|comp[eé]tenc|eligib"),
    ("responsibilities", r"responsibilit|typical day|what (you('ll| will)|will you) (be )?(do|doing|work)|what you'?ll do|the role$|duties|"
                         r"day[- ]to[- ]day|you will|accountabilit|your impact|key (tasks|activities)|achieve|opportunity to|"
                         r"responsabilit|t[aâ]ches"),
    ("about", r"about the|aper[cç]u|overview|summary|opportunity$|job description|description|who we are|the team|position|program"),
]
BULLETS = {"li"}


def to_lines(markup: str) -> list[tuple[str, bool]]:
    """[(text, looks_like_a_heading)] from HTML or plain text."""
    if not re.search(r"<[a-zA-Z/]", markup or ""):
        rows = [(l.strip(), False) for l in (markup or "").splitlines() if l.strip()]
    else:
        soup = BeautifulSoup(markup, "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        for br in soup.find_all("br"):
            br.replace_with("\n")
        for li in soup.find_all("li"):
            li.insert(0, "\n• ")
            li.append("\n")
        for tag in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
            tag.insert(0, "\n\x01")
            tag.append("\n")
        for tag in soup.find_all(["b", "strong", "u"]):
            inside = tag.get_text(" ", strip=True)
            block = tag.find_parent(["p", "div", "li"])
            if inside and (block is None or block.get_text(" ", strip=True).lstrip("•\n ").rstrip(": ") == inside.rstrip(": ")
                           or inside.endswith(":")):
                tag.insert(0, "\x01")
        for tag in soup.find_all(["p", "div", "ul", "ol", "tr", "section"]):
            tag.insert(0, "\n")
            tag.append("\n")
        rows = []
        for l in soup.get_text().split("\n"):
            marked = "\x01" in l
            l = re.sub(r"\s+", " ", l.replace("\x01", "")).strip()
            if l and l != "•":
                rows.append((l, marked))
    out = []
    for i, (text, marked) in enumerate(rows):
        short = len(text) <= 90 and not text.startswith(("•", "- ", "* "))
        # Some sites send plain text, where a heading is just a short line such as "Responsibilities".
        marked = marked or (short and i + 1 < len(rows) and len(text.split()) <= 6 and text[-1] not in ".,;!" and bool(heading_kind(text)))
        out.append((text, short and (marked or text.endswith((":", "?")) or (text.isupper() and len(text) > 5))))
    return out


def heading_kind(text: str) -> str:
    t = text.lower().replace("’", "'").strip(" :?*•-")
    return next((kind for kind, pat in HEADINGS if re.search(pat, t)), "")


def split_parts(lines: list[tuple[str, bool]]) -> dict[str, str]:
    parts: dict[str, list[str]] = {"about": [], "responsibilities": [], "basic": [], "preferred": []}
    now = "about"
    for text, is_heading in lines:
        if is_heading:
            kind = heading_kind(text)
            if kind:
                now = kind
                continue
            if now == "skip":           # an unknown heading after a skipped part: stay skipped
                continue
        else:
            # "Key Responsibilities: do this and that" on one line
            m = re.match(r"^([A-Z][^:.]{3,45}):\s+(\S.{15,})$", text)
            if m and heading_kind(m[1]) in parts and not text.startswith("•") and len(m[1].split()) <= 5:
                now, text = heading_kind(m[1]), m[2]
        if now in parts:
            parts[now].append(text)
    return {k: "\n".join(v) for k, v in parts.items()}


# ---------------------------------------------------------------- facts found in the text
MONTHS = "jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
DATE = rf"(?:(?:{MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+20\d\d|\d{{1,2}}\s+(?:{MONTHS})\.?,?\s+20\d\d|20\d\d-\d\d-\d\d|\d{{1,2}}/\d{{1,2}}/(?:20)?\d\d\b)"
DEADLINE = re.compile(
    r"(?:application deadline|deadline to apply|apply (?:by|before|no later than)|applications? (?:must be (?:received|submitted) by|"
    r"(?:will )?closes? on|due(?: by| on)?|deadline)|clos(?:e|ing) date|posting (?:closes|clos(?:e|ing)|end)s?(?: date)?|date limite|deadline(?: is)?)"
    rf"\W{{0,6}}(?:is |on |by |:|the |monday|tuesday|wednesday|thursday|friday|saturday|sunday|[\s,])*({DATE})", re.I)
AT_LEAST = re.compile(rf"at least until\s+({DATE})", re.I)


def parse_date(text) -> date | None:
    text = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", str(text or "").strip()).replace(",", "").replace(".", "")
    if m := re.match(r"\d{4}-\d\d-\d\d", text):
        text = m[0]
    text = re.sub(r"\bSept\b", "Sep", text, flags=re.I)
    for fmt in ("%Y-%m-%d", "%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


MONEY = r"(?:CA|C|US)?\$\s?\d[\d,]*(?:\.\d{1,2})?\s?k?"
PAY = re.compile(
    rf"{MONEY}(?:\s*(?:CAD|USD))?(?:\s*(?:-|–|—|to|and)\s*{MONEY})?(?:\s*(?:CAD|USD))?"
    r"(?:\s*(?:/|per|an?)\s*(?:hours?|hr|h|years?|yr|annum|weeks?|months?)\b|\s+(?:hourly|annually))?", re.I)
SKILLS = ["Python", "Java", "JavaScript", "TypeScript", "C++", "C#", "C", "Go", "Rust", "Kotlin", "Swift", "Scala", "Ruby", "PHP",
          "R", "MATLAB", "SQL", "NoSQL", "HTML", "CSS", "React", "Angular", "Vue", "Node.js", "Next.js", ".NET", "Spring",
          "Django", "Flask", "FastAPI", "PyTorch", "TensorFlow", "scikit-learn", "Pandas", "NumPy", "Spark", "Hadoop", "Kafka",
          "Airflow", "dbt", "Snowflake", "Databricks", "Tableau", "Power BI", "Excel", "AWS", "Azure", "GCP", "Google Cloud",
          "Docker", "Kubernetes", "Terraform", "Jenkins", "CI/CD", "Git", "GitHub", "Linux", "Bash", "PostgreSQL", "MySQL",
          "MongoDB", "Redis", "GraphQL", "REST", "Microservices", "Agile", "Scrum", "Jira", "LLM", "LLMs", "RAG", "NLP",
          "Machine learning", "Deep learning", "Computer vision", "CUDA", "ROS", "Selenium", "Figma", "SAP", "Salesforce",
          "Power Automate", "SharePoint", "VBA", "SAS"]
CASED = {"C", "R", "Go", "Rust", "Swift", "Spring", "Excel", "REST", "Git", "Bash", "Ruby", "Spark", "Flask", "Agile", "Scala",
         "RAG", "ROS", "SAS", "SAP", "Vue", "React", "Angular", "Pandas"}


def find_skills(text: str) -> str:
    found = []
    for s in SKILLS:
        before, after = r"(?<!\w)", r"(?![\w+#])"
        if s in ("C", "R"):                 # not R&D, C-suite or C.V.
            before, after = r"(?<![\w.&/+-])", r"(?![\w+#&'’-]|\.\w)"
        elif s == "Go":
            after = r"(?![\w-]|\s+(?:to|beyond|above|further|the|for|into|through)\b)"
        if re.search(before + re.escape(s) + after, text, 0 if s in CASED else re.I):
            found.append(s)
    if "LLMs" in found and "LLM" in found:
        found.remove("LLM")
    return ", ".join(found)


def find_documents(text: str) -> list[str]:
    t = text.lower()
    docs = []
    if re.search(r"\b(resume|résumé|curriculum vitae|cv)\b", t):
        docs.append("Resume")
    if re.search(r"cover letter|lettre (de motivation|de pr[eé]sentation)", t) and not re.search(r"cover letters? (is|are) (not required|optional)|no cover letter", t):
        docs.append("Cover letter")
    if re.search(r"\btranscripts?\b|relev[eé]s? de notes", t):
        docs.append("Transcript")
    if re.search(r"(letters?|list) of reference|reference letters?|(two|three|2|3) references", t):
        docs.append("References")
    if re.search(r"(submit|include|attach|provide|link to|share)[^.\n]{0,40}\bportfolio\b", t):
        docs.append("Portfolio")
    return docs


def find_term(title: str, text: str) -> str:
    bits = []
    m = re.search(r"\b(summer|fall|winter|spring)(\s*/\s*fall)?\s*(20\d\d)|\b(20\d\d)\s+(summer|fall|winter|spring)\b", title, re.I)
    if m:
        bits.append(f"{m[1]}{m[2] or ''} {m[3]}".title() if m[1] else f"{m[5]} {m[4]}".title())
    elif m := re.search(r"\b(?:start(?:s|ing)?|begin(?:s|ning)?|from)\W+(?:date\W+)?(?:in |on |early |mid-?|late )?((?:may|june)(?:\s+\d{1,2})?,?\s+20\d\d)", text, re.I):
        bits.append(f"Starts {m[1]}")
    m = re.search(r"\b(\d{1,2}(?:\s*(?:-|–|/|,|or|to)\s*(?:or\s*)?\d{1,2})*)[\s-]*months?\b", title, re.I) or re.search(
        r"\b(4|8|12|16)[\s-]*months?[\s-]*(?:term|co-?op|internship|work term|placement|contract)", text, re.I)
    if m:
        bits.append(f"{m[1]} months")
    return ", ".join(bits)


def find_mode(text: str) -> str:
    if re.search(r"\bhybrid\b", text, re.I):
        return "Hybrid"
    if re.search(r"\b(fully|100%) remote\b|\bremote (position|role|internship|opportunity)\b", text, re.I):
        return "Remote"
    if re.search(r"\b(on-?site|in[- ](office|person)) (position|role|\d|five|5)|\bfully on-?site\b", text, re.I):
        return "On-site"
    return ""


DAY_BEFORE = re.compile(r"11:59\s*p\.?m\.?[^.]{0,20}\b(?:on )?the day (?:prior to|before)", re.I)


def settle_deadline(d: Details, today: date) -> date | None:
    """Use the earliest believable date. Missing a deadline costs more than applying a day early."""
    said = parse_date(m[1]) if (m := DEADLINE.search(d.full_text)) else None
    listed = d.deadline
    if (listed or said) and DAY_BEFORE.search(d.full_text):     # e.g. RBC
        listed = (listed or said) - timedelta(days=1)
        d.notes.append("This employer closes at 11:59 PM the day before the date it lists, so the deadline here is a day earlier.")
    if said and listed and said != listed:
        other = max(said, listed)
        if min(said, listed) >= today:
            d.notes.append(f"The posting also mentions {other:%b} {other.day}, {other.year}. The earlier date is used here.")
            return min(said, listed)
        d.notes.append(f"The posting gives two deadlines, {min(said, listed)} and {other}. Check the page.")
        return other
    return listed or said


def fill_from_text(d: Details, markup: str, today: date | None = None) -> Details:
    today = today or date.today()
    lines = to_lines(markup)
    d.full_text = "\n".join(t for t, _ in lines)
    parts = split_parts(lines)
    d.about, d.responsibilities = d.about or parts["about"], d.responsibilities or parts["responsibilities"]
    d.basic, d.preferred = d.basic or parts["basic"], d.preferred or parts["preferred"]
    d.deadline = settle_deadline(d, today)
    if not d.deadline and (m := AT_LEAST.search(d.full_text)):
        d.notes.append(f"Accepting applications at least until {m[1]}, so it could close any time after.")
    if not d.pay:
        amounts = [m[0].strip() for m in PAY.finditer(d.full_text)]
        d.pay = next((a for a in amounts if re.search(r"hour|hr|/h|year|yr|annum|annual|week|month|-|–|—|to", a, re.I)), "")
    d.term = d.term or find_term(d.title, d.full_text)
    d.work_mode = d.work_mode or find_mode(d.full_text)
    d.skills = d.skills or find_skills(d.full_text)
    d.documents = list(dict.fromkeys(d.documents + find_documents(d.full_text)))
    return d


# ---------------------------------------------------------------- one reader per hiring system
MODES = {"remote": "Remote", "hybrid": "Hybrid", "onsite": "On-site", "on-site": "On-site"}


def _workday(url: str, web) -> Details | None:
    s = urlsplit(url)
    parts = [p for p in s.path.split("/") if p]
    if parts and re.fullmatch(r"[a-z]{2}-[A-Za-z]{2}", parts[0]):
        parts = parts[1:]
    if parts and parts[-1].lower() in ("apply", "login"):
        parts = parts[:-1]
    if len(parts) < 3 or parts[1] not in ("job", "details"):
        return None
    parts[1] = "job"
    tenant = s.netloc.split(".")[0]
    info = web.get(f"https://{s.netloc}/wday/cxs/{tenant}/{'/'.join(parts)}").json()["jobPostingInfo"]
    d = Details(title=info.get("title", ""), location=info.get("location", ""), job_id=info.get("jobReqId", ""),
                deadline=parse_date(info.get("endDate")), posted=parse_date(info.get("startDate")),
                work_mode=MODES.get(str(info.get("remoteType", "")).lower(), ""))
    if info.get("additionalLocations"):
        d.location = "; ".join([d.location, *info["additionalLocations"]])
    return fill_from_text(d, info.get("jobDescription", ""))


def _greenhouse(token: str, number: str, web) -> Details:
    j = web.get(f"https://boards-api.greenhouse.io/v1/boards/{quote(token)}/jobs/{number}?questions=true").json()
    d = Details(title=j.get("title", ""), company=j.get("company_name", ""), location=(j.get("location") or {}).get("name", ""),
                deadline=parse_date(j.get("application_deadline")), posted=parse_date(j.get("first_published")),
                job_id=str(j.get("requisition_id") or number))
    custom = 0
    for q in j.get("questions") or []:
        if not q.get("required"):
            continue
        label = (q.get("label") or "").lower()
        names = {f.get("name", "") for f in q.get("fields") or []}
        for name, pat in (("Resume", "resume|cv"), ("Cover letter", "cover letter"), ("Transcript", "transcript"), ("Portfolio", "portfolio")):
            if re.search(rf"\b({pat})\b", label):
                d.documents.append(name)
        if any(f.get("type") == "textarea" for f in q.get("fields") or []) and not names & {"resume_text", "cover_letter_text"}:
            custom += 1
    if custom:
        d.documents.append("Application questions")
    return fill_from_text(d, html.unescape(j.get("content", "")))


def _lever(url: str, web) -> Details | None:
    s = urlsplit(url)
    parts = [p for p in s.path.split("/") if p]
    if len(parts) < 2:
        return None
    api = "api.eu.lever.co" if ".eu." in s.netloc else "api.lever.co"
    j = web.get(f"https://{api}/v0/postings/{parts[0]}/{parts[1]}").json()
    cats = j.get("categories") or {}
    d = Details(title=j.get("text", ""), location="; ".join(cats.get("allLocations") or [cats.get("location") or ""]),
                work_mode=MODES.get(str(j.get("workplaceType", "")).lower(), ""))
    if j.get("createdAt"):
        d.posted = datetime.fromtimestamp(j["createdAt"] / 1000).date()
    lists = "".join(f"<h3>{l.get('text', '')}</h3><ul>{l.get('content', '')}</ul>" for l in j.get("lists") or [])
    return fill_from_text(d, (j.get("description") or "") + lists + "<h3>Additional: about us</h3>" + (j.get("additional") or ""))


def _ashby(url: str, web, cache: dict) -> Details | None:
    parts = [unquote(p) for p in urlsplit(url).path.split("/") if p]
    if len(parts) < 2:
        return None
    if parts[0] not in cache:
        cache[parts[0]] = web.get(f"https://api.ashbyhq.com/posting-api/job-board/{quote(parts[0])}?includeCompensation=true").json()
    j = next((x for x in cache[parts[0]].get("jobs", []) if x.get("id") == parts[1]), None)
    if not j:
        return None
    places = [j.get("location") or ""] + [x.get("location", "") for x in j.get("secondaryLocations") or []]
    d = Details(title=j.get("title", ""), location="; ".join(p for p in places if p), posted=parse_date(j.get("publishedAt")),
                work_mode=MODES.get(str(j.get("workplaceType", "")).lower(), ""),
                pay=(j.get("compensation") or {}).get("compensationTierSummary") or "")
    return fill_from_text(d, j.get("descriptionHtml") or j.get("descriptionPlain") or "")


def _bamboo(url: str, web) -> Details | None:
    s = urlsplit(url)
    m = re.search(r"/careers/(\d+)", s.path)
    if not m:
        return None
    result = web.get(f"https://{s.netloc}/careers/{m[1]}/detail").json()["result"]
    j, form = result["jobOpening"], result.get("formFields") or {}
    loc = j.get("location") or {}
    d = Details(title=j.get("jobOpeningName", ""), posted=parse_date(j.get("datePosted")), pay=j.get("compensation") or "",
                location=", ".join(x for x in (loc.get("city"), loc.get("state"), loc.get("addressCountry")) if x))
    for key, name in (("resumeFileId", "Resume"), ("coverLetterFileId", "Cover letter")):
        if (form.get(key) or {}).get("isRequired"):
            d.documents.append(name)
    return fill_from_text(d, j.get("description", ""))


def _recruitee(url: str, web) -> Details | None:
    s = urlsplit(url)
    m = re.search(r"/o/([^/]+)", s.path)
    if not m:
        return None
    j = web.get(f"https://{s.netloc}/api/offers/{m[1]}").json()["offer"]
    d = Details(title=j.get("title", ""), company=j.get("company_name", ""), location=j.get("location", ""),
                posted=parse_date(j.get("published_at") or j.get("created_at")),
                work_mode="Hybrid" if j.get("hybrid") else "Remote" if j.get("remote") else "On-site" if j.get("on_site") else "")
    if j.get("requirements"):
        d.basic = "\n".join(t for t, _ in to_lines(j["requirements"]))
    return fill_from_text(d, (j.get("description") or "") + "<h3>Requirements</h3>" + (j.get("requirements") or ""))


def _find_posting(node) -> dict | None:
    if isinstance(node, list):
        return next((r for n in node if (r := _find_posting(n))), None)
    if isinstance(node, dict):
        kind = node.get("@type")
        if kind == "JobPosting" or isinstance(kind, list) and "JobPosting" in kind:
            return node
        return _find_posting(node.get("@graph"))
    return None


def believable(end: date | None, today: date) -> date | None:
    """Some systems fill in an automatic expiry about six months out. That isn't a deadline."""
    return end if end and (end - today).days <= 120 else None


def _any_page(url: str, web, today: date) -> Details | None:
    """Most other career sites embed a standard JobPosting block for search engines."""
    target = url
    if "icims.com" in urlsplit(url).netloc:
        target = url.split("?")[0] + "?in_iframe=1"
    soup = BeautifulSoup(web.get(target).text, "html.parser")
    posting = None
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            posting = _find_posting(json.loads(tag.string or "", strict=False))
        except ValueError:
            continue
        if posting:
            break
    if posting:
        org = posting.get("hiringOrganization")
        spots = posting.get("jobLocation") or []
        places = []
        for p in spots if isinstance(spots, list) else [spots]:
            a = p.get("address") if isinstance(p, dict) else None
            if isinstance(a, dict):
                country = a.get("addressCountry")
                country = country.get("name") if isinstance(country, dict) else country
                places.append(", ".join(str(x) for x in (a.get("addressLocality"), a.get("addressRegion"), country) if x))
        d = Details(title=str(posting.get("title") or ""), company=str(org.get("name") or "") if isinstance(org, dict) else "",
                    location="; ".join(dict.fromkeys(p for p in places if p)),
                    deadline=believable(parse_date(posting.get("validThrough")), today), posted=parse_date(posting.get("datePosted")),
                    work_mode="Remote" if posting.get("jobLocationType") == "TELECOMMUTE" else "")
        text = str(posting.get("description") or "")
        return fill_from_text(d, html.unescape(text) if "&lt;" in text else text)
    # SAP SuccessFactors pages (CN, Deloitte, Scotiabank...) spread the text over several blocks.
    best = ""
    for css in ('[itemprop="description"]', ".jobdescription", ".joblayouttoken", ".jobDisplay", ".article__content"):
        blocks = [b for b in soup.select(css) if not any(p in soup.select(css) for p in b.parents)]
        markup = "".join(f"<div>{b}</div>" for b in blocks)
        if len(BeautifulSoup(markup, "html.parser").get_text(strip=True)) > 1.2 * len(BeautifulSoup(best, "html.parser").get_text(strip=True)):
            best = markup
    if len(BeautifulSoup(best, "html.parser").get_text(strip=True)) > 300:
        def prop(name: str) -> str:
            t = soup.find(attrs={"itemprop": name})
            return (t.get("content") or t.get_text(" ", strip=True)) if t else ""
        return fill_from_text(Details(title=prop("title"), posted=parse_date(prop("datePosted"))), best)
    return None


def read_posting(url: str, web, cache: dict, today: date) -> Details | None:
    """None when the site gives us nothing readable. Raises web.Blocked when it limits us."""
    host = urlsplit(url).netloc.lower()
    query = parse_qs(urlsplit(url).query)
    d = None
    if "myworkdayjobs.com" in host:
        d = _workday(url, web)
    elif "greenhouse.io" in host and (m := re.search(r"/([^/]+)/jobs/(\d+)", urlsplit(url).path)):
        d = _greenhouse(m[1], m[2], web)
    elif "greenhouse.io" in host and query.get("for") and query.get("token"):
        d = _greenhouse(query["for"][0], query["token"][0], web)
    elif "lever.co" in host:
        d = _lever(url, web)
    elif "ashbyhq.com" in host:
        d = _ashby(url, web, cache)
    elif "bamboohr.com" in host:
        d = _bamboo(url, web)
    elif "recruitee.com" in host:
        d = _recruitee(url, web)
    else:
        d = _any_page(url, web, today)
    if not d or len(d.full_text) < 200:
        return None
    if d.deadline and d.deadline < today:
        d.notes.append(f"The posting lists {d.deadline:%b} {d.deadline.day}, {d.deadline.year} as its deadline, which has passed.")
    d.job_id = d.job_id or (i if len(i := job_id(url)) < 30 else "")
    return d
