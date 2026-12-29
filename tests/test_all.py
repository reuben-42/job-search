"""Offline tests: python -m pytest"""
import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
import yaml

from finder import details, discord, lists, main, notion, rules
from finder.match import Matcher, clean_url, company_key, job_id
from finder.models import Details, Job
from finder.web import Blocked, Web

CFG = yaml.safe_load((main.ROOT / "config.yaml").read_text(encoding="utf-8"))
TODAY = date(2026, 12, 28)
WD = "https://rbc.wd3.myworkdayjobs.com/RBCEARLYTALENT1/job/TORONTO/Summer-2027-Data-Analyst_R-0000194713"


def job(title="Software Developer Intern", company="Acme", url="https://acme.com/jobs/12345", **kw):
    kw.setdefault("locations", ["Toronto, ON, Canada"])
    kw.setdefault("posted", TODAY)
    return Job(company=company, title=title, url=url, **kw)


def matcher(*rows):
    m = Matcher(CFG["company_aliases"])
    for r in rows:
        m.add(*r)
    return m


# ---- lists
def test_table_reads_repeat_company_closed_rows_and_ages():
    md = """
| Company | Role | Location | Apply | Date Posted |
|---|---|---|:-:|---|
| Autodesk | Software Developer Intern | Toronto, ON | [![Apply](https://img/x)](https://a.ai/job/1) | Dec 25, 2026 |
| ↳ | Cloud Intern | Montreal, QC | [![Apply](https://img/x)](https://a.ai/job/2) | Dec 24, 2026 |
| GE | Programming Intern | Bromont, QC | Closed🔒 | Dec 17, 2026 |

| Company | Position | Location | Posting | Age |
|---|---|---|---|---|
| <a href="https://n.com"><strong>NVIDIA</strong></a> | I Software Intern | Toronto, Canada | <a href="https://n.com/j_JR1"><img src="i"/></a> | 26d |
"""
    got = lists.read_table(md, "x", TODAY)
    assert [(j.company, j.title, j.url) for j in got] == [
        ("Autodesk", "Software Developer Intern", "https://a.ai/job/1"),
        ("Autodesk", "Cloud Intern", "https://a.ai/job/2"), ("NVIDIA", "Software Intern", "https://n.com/j_JR1")]
    assert got[2].posted == date(2026, 12, 2)


def test_one_broken_list_does_not_stop_the_rest():
    def fetch(url):
        if "SimplifyJobs" in url:
            raise OSError("down")
        return SimpleNamespace(json=lambda: [{"active": True, "company_name": "A", "title": "T", "url": "https://a", "season": "Summer"}],
                               text="| Company | Role | Location | Apply |\n| A | T | Toronto, ON | [x](https://a/1) |")
    jobs, failed = lists.read_all(CFG, fetch, TODAY)
    assert failed == ["SimplifyJobs"] and jobs and jobs[-1].terms == ["Summer 2027"]


# ---- rules
@pytest.mark.parametrize("places,ok", [
    (["Toronto, ON, Canada"], True), (["Remote in Canada"], True), (["Mississauga, ON"], True), (["Canada", "Santa Clara, CA"], True),
    (["Ontario, CA"], False), (["San Jose, CA"], False), (["Vancouver, WA"], False), (["Remote"], False), (["London, UK"], False)])
def test_place(places, ok):
    assert rules.place_ok(job(locations=places), False) is ok


@pytest.mark.parametrize("terms,text,ok", [
    ([], "Software Intern", True), ([], "Software Intern Winter 2027", False), ([], "Intern May 2027 12 Months", True),
    (["Winter 2027"], "Software Intern", False), (["Winter 2027", "Summer 2027"], "x", True),
    (["Spring 2027"], "Software Developer Intern May 2027 12 Months", True), ([], "2026 Summer Intern", False),
    ([], "Summer/Fall 2027 Data Analyst", True), ([], "Fall 2027 Developer", False), ([], "2027 Summer Student", True)])
def test_term(terms, text, ok):
    assert rules.term_ok(terms, text, 2027) is ok


@pytest.mark.parametrize("title,ok", [
    ("Software Developer Intern", True), ("AI Engineer Intern - HR", True), ("Mechanical Engineering Co-op", False),
    ("Sales Analytics Intern", True), ("Marketing Content Intern", False), ("GenAI Engineer Co-op", True),
    ("Risk Analyst Internship", True), ("Analog Layout Intern", False),
    ("Technical Product Manager Intern", False), ("Product Management Intern - AI Software", False), ("Data Product Developer Intern", True)])
def test_field(title, ok):
    assert rules.field_ok(title, CFG) is ok


def test_level():
    assert not rules.level_ok(job("PhD Research Intern"))
    assert rules.level_ok(job("Research Intern - BS/MS/PhD"))
    assert not rules.level_ok(job(degrees=["PhD", "Master's"]))


def test_start_date():
    old, first = job(posted=CFG["start_date"] - timedelta(days=1)), job(posted=CFG["start_date"], url="https://acme.com/jobs/99999")
    assert rules.choose([old, first], CFG, matcher())[0] == [first]


def test_jobs_already_looked_at_are_not_opened_again(world):
    world.jobs = [job(terms=["Summer 2027"]), job("Data Analyst Intern", url="https://acme.com/jobs/777", terms=["Summer 2027"])]
    world.pages = {"*": standard()}
    opened = []
    get = FakeWeb.get
    FakeWeb.get = lambda self, url: opened.append(url) or get(self, url)
    try:
        main.main([])
        assert len(opened) == 2
        world.jobs.append(job("ML Intern", url="https://acme.com/jobs/888", terms=["Summer 2027"]))
        main.main([])
        assert opened[2:] == ["https://acme.com/jobs/888"]
    finally:
        FakeWeb.get = get


def test_repost_survives_but_same_closed_link_does_not():
    old = job("Developer Intern", "RBC", WD, closed=True)
    repost = job("Developer Intern", "RBC", WD + "-1")
    assert rules.choose([old, repost], CFG, matcher())[0] == [repost]
    assert rules.choose([old, job("Developer Intern", "RBC", WD)], CFG, matcher())[0] == []


def test_another_list_can_reveal_the_wrong_term_or_grad_only():
    vague, winter = job(url="https://acme.com/a"), job(url="https://x.com/b", terms=["Winter 2027"])
    assert rules.choose([vague, winter], CFG, matcher())[0] == []
    grad = job(degrees=["PhD"], url="https://acme.com/jobs/12345?ref=x")
    assert rules.choose([grad, job(terms=["Summer 2027"])], CFG, matcher())[0] == []


# ---- matching
def test_links_and_ids():
    assert clean_url("https://jobs.lever.co/a/b/apply?utm_source=x") == clean_url("https://jobs.lever.co/a/b/")
    assert clean_url("https://x.com/careers?job=1") != clean_url("https://x.com/careers?job=2")
    assert clean_url("https://go.vansh.nyc/ZK") != clean_url("https://go.vansh.nyc/Zk")
    assert job_id(WD + "-2") == "R-0000194713"
    assert job_id("https://jobs.rbc.com/ca/en/job/R-0000194713/Summer-2027") == "R-0000194713"
    assert company_key("Royal Bank of Canada", CFG["company_aliases"]) == company_key("RBC", CFG["company_aliases"])


def test_applied_job_is_recognised_on_another_site():
    m = matcher(("RBC", "Data Analyst, Personal Banking", "https://jobs.rbc.com/ca/en/job/R-0000194713/x", "R-0000194713", ["Toronto"]))
    assert m.find("Royal Bank of Canada", "Data Analyst Intern - Personal Banking", WD + "-1", ["Toronto, ON, Canada"])
    assert not m.find("Royal Bank of Canada", "Data Analyst Intern", WD.replace("194713", "195115"), ["Toronto, ON, Canada"])


def test_same_title_different_job_numbers_are_different_jobs():
    m = matcher(("BMO", "Software Developer Co-op", "https://bmo.wd3.myworkdayjobs.com/Campus/job/T/SD_R260031568", "", ["Toronto, ON"]))
    assert not m.find("Bank of Montreal", "Software Developer Intern", "https://bmo.wd3.myworkdayjobs.com/Campus/job/T/SD_R260031597", ["Toronto, ON"])
    assert m.find("Bank of Montreal", "Software Developer Intern", "https://bmo.wd3.myworkdayjobs.com/External/job/T/SD_R260031568-2", ["Toronto, ON"])


# ---- reading postings
HTML = """<p><b>About the role</b></p><p>Join us for a 4-month co-op term.</p>
<p><strong>What you'll do:</strong></p><ul><li>Build pipelines in <b>Python</b></li><li>Write SQL</li></ul>
<h3>What do you need to succeed?</h3><p><b>Must-have</b></p><ul><li>Enrolled in Computer Science</li></ul>
<p><b>Nice-to-have</b></p><ul><li>AWS or Docker</li></ul>
<p><b>What's in it for you?</b></p><ul><li>Great perks</li></ul>
<p>Pay: $28.50 - $32.00 per hour. This is a hybrid role. Apply with your resume, cover letter and unofficial transcript.</p>
<p>Application Deadline: January 15, 2027</p>""" + "<p>We value every person who applies here.</p>" * 3


def check_parts(d):
    assert "Build pipelines in Python" in d.responsibilities and "SQL" in d.responsibilities
    assert "Computer Science" in d.basic and "AWS" not in d.basic
    assert "AWS or Docker" in d.preferred and "perks" not in d.preferred
    assert d.skills == "Python, SQL, AWS, Docker"
    assert d.pay == "$28.50 - $32.00 per hour" and d.work_mode == "Hybrid"
    assert d.documents == ["Resume", "Cover letter", "Transcript"]


class FakeWeb:
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def get(self, url):
        self.asked.append(url)
        page = self.pages[url] if url in self.pages else next((v for k, v in self.pages.items() if k == "*"), None)
        if isinstance(page, Exception):
            raise page
        if page is None:
            raise OSError("404")
        return SimpleNamespace(text=page if isinstance(page, str) else "", json=lambda: page, url=url)


def test_workday():
    api = "https://rbc.wd3.myworkdayjobs.com/wday/cxs/rbc/RBCEARLYTALENT1/job/TORONTO/Summer-2027-Data-Analyst_R-0000194713"
    web = FakeWeb({api: {"jobPostingInfo": {"title": "Summer 2027 Data Analyst (4 Months)", "jobDescription": HTML, "location": "TORONTO",
                                            "endDate": "2027-01-18", "startDate": "2026-12-14", "jobReqId": "R-0000194713"}}})
    d = details.read_posting(WD.replace("com/RBC", "com/en-US/RBC") + "/apply", web, {}, TODAY)
    check_parts(d)
    assert d.deadline == date(2027, 1, 15) and "Jan 18, 2027" in d.notes[0]       # earlier date wins, conflict noted
    assert d.job_id == "R-0000194713" and d.term == "Summer 2027, 4 months"


def test_greenhouse_required_questions():
    web = FakeWeb({"https://boards-api.greenhouse.io/v1/boards/roblox/jobs/8386080?questions=true": {
        "title": "SWE Intern", "content": HTML.replace("<", "&lt;").replace(">", "&gt;"), "application_deadline": None,
        "questions": [{"label": "Transcript", "required": True, "fields": [{"name": "q1", "type": "input_file"}]},
                      {"label": "Why us?", "required": True, "fields": [{"name": "q2", "type": "textarea"}]}]}})
    d = details.read_posting("https://job-boards.greenhouse.io/roblox/jobs/8386080", web, {}, TODAY)
    assert set(d.documents) == {"Transcript", "Application questions", "Resume", "Cover letter"}
    assert d.deadline == date(2027, 1, 15)


def test_lever_bamboo_recruitee_ashby():
    web = FakeWeb({
        "https://api.lever.co/v0/postings/waabi/abc": {"text": "Intern", "description": HTML, "lists": [], "workplaceType": "hybrid", "categories": {"location": "Toronto"}},
        "https://m.bamboohr.com/careers/141/detail": {"result": {"jobOpening": {"jobOpeningName": "IT Intern", "description": HTML, "compensation": "$22-$26/hour",
            "location": {"city": "Toronto"}}, "formFields": {"resumeFileId": {"isRequired": True}, "coverLetterFileId": {"isRequired": False}}}},
        "https://h.recruitee.com/api/offers/x-1": {"offer": {"title": "Researcher", "description": "<p>" + "text " * 60 + "</p>", "requirements": "<ul><li>C++</li></ul>", "on_site": True}},
        "https://api.ashbyhq.com/posting-api/job-board/peri?includeCompensation=true": {"jobs": [{"id": "u1", "title": "ML Intern", "descriptionHtml": HTML,
            "compensation": {"compensationTierSummary": "CA$30 per hour"}, "secondaryLocations": []}]}})
    check_parts(details.read_posting("https://jobs.lever.co/waabi/abc/apply", web, {}, TODAY))
    assert details.read_posting("https://m.bamboohr.com/careers/141/", web, {}, TODAY).pay == "$22-$26/hour"
    r = details.read_posting("https://h.recruitee.com/o/x-1", web, {}, TODAY)
    assert "C++" in r.basic and r.work_mode == "On-site"
    cache = {}
    for _ in range(2):
        assert details.read_posting("https://jobs.ashbyhq.com/peri/u1/application?embed=true", web, cache, TODAY).pay == "CA$30 per hour"
    assert sum("ashby" in u for u in web.asked) == 1


def test_any_page_with_standard_job_data():
    data = {"@graph": [{"@type": "JobPosting", "title": "Dev Intern", "description": HTML, "validThrough": "2027-01-20T00:00", "hiringOrganization": {"name": "Acme"}}]}
    web = FakeWeb({"*": f'<html><script type="application/ld+json">{json.dumps(data)}</script></html>'})
    d = details.read_posting("https://jobs.acme.com/dev/9912", web, {}, TODAY)
    check_parts(d)
    assert d.deadline == date(2027, 1, 15) and d.company == "Acme"
    assert details.read_posting("https://jobs.acme.com/x", FakeWeb({"*": "<html>Enable JavaScript</html>"}), {}, TODAY) is None


@pytest.mark.parametrize("heading,kind", [        # headings seen on real postings
    ("Opportunity", "about"), ("Who We Are:", "about"), ("What’s in it for you?", "skip"), ("What you will learn:", "responsibilities"),
    ("Required skills:", "basic"), ("About SOTI", "skip"), ("What Are You Waiting For? Apply Today!", "skip"), ("Job Summary", "about"),
    ("Main Responsibilities", "responsibilities"), ("Working Conditions", "skip"), ("Education/Certification/Designation", "basic"),
    ("Competencies", "basic"), ("What you'll be doing", "responsibilities"), ("What we need to see", "basic"),
    ("Ways to stand out from the crowd", "preferred"), ("What You Bring", "basic"), ("Great to have (but not required)", "preferred"),
    ("About the ideal candidate:", "basic"), ("About the job", "about"), ("Salary:", "skip"), ("Must-have", "basic"),
    ("What will you do?", "responsibilities"), ("What do you need to succeed?", "basic"), ("Nice-to-have", "preferred"),
    ("Qualifications:", "basic"), ("About the Team", "about"), ("About you", "basic"), ("Preferred Qualifications", "preferred"),
    ("Basic Qualifications", "basic"), ("Technical Skills/Knowledge", "basic"), ("The Fine Print", "skip"), ("Job Description", "about")])
def test_headings(heading, kind):
    assert details.heading_kind(heading) == kind


@pytest.mark.parametrize("text,want", [
    ("Applications will close on 15 January 2027", date(2027, 1, 15)), ("Apply by Friday, Jan. 8th, 2027!", date(2027, 1, 8)),
    ("Deadline: 2027-02-01", date(2027, 2, 1)), ("Application Deadline: 01/18/2027", date(2027, 1, 18)),
    ("Posting End Date: 02/27/27", date(2027, 2, 27)),
    ("Applications accepted at least until December 6, 2026", None), ("Founded on May 1, 2010. No deadline given.", None)])
def test_deadlines(text, want):
    assert details.fill_from_text(Details(), text).deadline == want


def test_plain_text_headings_and_fake_expiry():
    body = "Position Overview\nWe build tools.\nResponsibilities\n* Write code\n* Fix bugs\nMinimum Qualifications\n* Java\nPreferred Qualifications\n* Kotlin\n" + "x" * 200
    data = {"@type": "JobPosting", "title": "Dev", "description": body, "validThrough": "2027-06-12"}
    d = details.read_posting("https://a.eightfold.ai/careers/job/1", FakeWeb({"*": f'<script type="application/ld+json">{json.dumps(data)}</script>'}), {}, TODAY)
    assert d.deadline is None and "Write code" in d.responsibilities and "Java" in d.basic and "Kotlin" in d.preferred


def test_page_text_spread_over_blocks():
    page = ('<span itemprop="title">Dev</span><span itemprop="description">' + "Intro. " * 50 + "</span>"
            '<div class="joblayouttoken"><b>Main Responsibilities</b><p>' + "Build things. " * 40 + '</p></div>'
            '<div class="joblayouttoken"><p>Posting End Date: 02/27/27</p></div>')
    d = details.read_posting("https://careers.cn.ca/job/x/608484617/", FakeWeb({"*": page}), {}, TODAY)
    assert "Build things" in d.responsibilities and d.deadline == date(2027, 2, 27) and d.title == "Dev"


def settle(listed, body):
    return details.fill_from_text(Details(deadline=listed), body, TODAY)


def test_which_deadline_wins():
    before = "Applications will be accepted until 11:59 PM on the day prior to the application deadline date above."
    assert settle(date(2027, 1, 18), "The formal application deadline is January 17, 2027. " + before).deadline == date(2027, 1, 17)   # RBC
    assert settle(date(2027, 1, 18), before).deadline == date(2027, 1, 17)
    assert settle(date(2027, 1, 18), "Application Deadline: 12/27/2027").deadline == date(2027, 1, 18)                                # BMO
    assert settle(date(2027, 1, 18), "Application Deadline: 12/01/2026").deadline == date(2027, 1, 18)


def test_skills_do_not_invent_c_or_r():
    assert details.find_skills("Work with R&D on C-suite reporting. Go to market. Rest easy.") in ("", "Go")
    assert details.find_skills("Python, R, C and C++") == "Python, C++, C, R"


# ---- web
def test_blocked_site_is_left_alone(monkeypatch):
    calls = []

    class Resp:
        status_code, headers = 429, {}
        def __enter__(self): return self
        def __exit__(self, *a): pass
    w = Web(0, sleep=lambda s: None)
    monkeypatch.setattr(w.session, "get", lambda *a, **k: calls.append(a) or Resp())
    for _ in range(3):
        with pytest.raises(Blocked):
            w.get("https://busy.com/a")
    assert len(calls) == 1
    with pytest.raises(ValueError):
        w.get("file:///etc/passwd")


# ---- the whole run, with a fake Notion and Discord
class FakeNotion:
    def __init__(self, rows=()):
        self.pages = {r["id"]: r for r in rows}
        self.headers, self.posts, self.fail_after = {}, [], None

    def request(self, method, url, json=None, timeout=0):
        path = url.removeprefix(notion.API)
        body, code = {}, 200
        if path.startswith("/databases/"):
            body = {"data_sources": [{"id": "ds"}]}
        elif path == "/data_sources/ds":
            body = {"properties": {n: {"type": t} for n, t in notion.NEEDED.items()}}
            body["properties"]["Status"]["status"] = {"options": [{"name": "Found"}, {"name": "To apply"}]}
        elif path.endswith("/query"):
            body = {"results": list(self.pages.values()), "has_more": False}
        elif path == "/pages":
            if self.fail_after is not None and len(self.posts) >= self.fail_after:
                code, body = 400, {"message": "boom"}
            else:
                self.posts.append(json)
                for p in json["properties"].values():
                    for t in p.get("rich_text", []) + p.get("title", []):
                        assert 0 < len(t["text"]["content"]) <= 2000
                assert len(json["children"]) <= 100
                pid = f"new{len(self.posts)}"
                self.pages[pid] = row(pid, **{k: v for k, v in _plain(json["properties"]).items()})
                body = {"id": pid, "url": f"https://notion.so/{pid}"}
        elif method == "PATCH":
            self.posts.append((path, json))
        return SimpleNamespace(status_code=code, headers={}, json=lambda: body)


def _plain(props):
    out = {}
    for k, v in props.items():
        kind = next(iter(v))
        out[k] = ("".join(t["text"]["content"] for t in v[kind]) if kind in ("title", "rich_text") else
                  [o["name"] for o in v[kind]] if kind == "multi_select" else v[kind].get("start") or v[kind].get("name") if isinstance(v[kind], dict) else v[kind])
    return out


def row(pid, **vals):
    props = {}
    for n, kind in notion.NEEDED.items():
        v = vals.get(n)
        props[n] = {"type": kind, kind: ([{"plain_text": v}] if v else []) if kind in ("title", "rich_text") else
                    ({"name": v} if v else None) if kind in ("select", "status") else
                    [{"name": x} for x in v or []] if kind == "multi_select" else ({"start": v} if v else None) if kind == "date" else v}
    return {"id": pid, "url": f"https://notion.so/{pid}", "properties": props}


@pytest.fixture
def world(monkeypatch, tmp_path):
    w = SimpleNamespace(notion=FakeNotion(), sent=[], discord_status=204, jobs=[job(closed=True)], pages={}, failed=[])
    monkeypatch.setattr(main, "STATE", tmp_path / "state.json")
    monkeypatch.setenv("NOTION_TOKEN", "t")
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord/secret")
    monkeypatch.setattr(main, "Notion", lambda tok, db: notion.Notion(tok, db, session=w.notion, sleep=lambda s: None))
    monkeypatch.setattr(main, "Web", lambda wait: FakeWeb(w.pages))
    monkeypatch.setattr(main.lists, "read_all", lambda *a: ([Job(**vars(j)) for j in w.jobs], w.failed))
    monkeypatch.setattr(main, "datetime", SimpleNamespace(now=lambda tz: SimpleNamespace(date=lambda: w.today)))
    w.today = TODAY

    def post(url, json, timeout):
        if w.discord_status < 400:
            w.sent.append(json)
        return SimpleNamespace(status_code=w.discord_status, headers={})
    real = discord.send
    monkeypatch.setattr(main.discord, "send", lambda hook, p: real(hook, p, post=post, sleep=lambda s: None))
    return w


def text(w):
    return "\n".join(m["embeds"][0]["title"] + "\n" + m["embeds"][0]["description"] for m in w.sent)


def standard(html=HTML):
    return f'<script type="application/ld+json">{json.dumps({"@type": "JobPosting", "title": "Dev Intern (Summer 2027)", "description": html})}</script>'


def test_run_adds_once_and_alerts_once(world):
    world.jobs = [job(terms=["Summer 2027"])]
    world.pages = {"*": standard()}
    assert main.main([]) == 0
    props = _plain(world.notion.posts[0]["properties"])
    assert props["Status"] == "Found" and props["Deadline"] == "2027-01-15" and props["Source"] == "GitHub repo"
    assert "1 new job" in text(world) and "due Jan 15" in text(world) and "resume, cover letter, transcript" in text(world)
    world.sent.clear()
    assert main.main([]) == 0
    assert len(world.notion.posts) == 1 and world.sent == []


def test_deleted_row_does_not_come_back(world):
    world.jobs, world.pages = [job(terms=["Summer 2027"])], {"*": standard()}
    main.main([])
    world.notion.pages.clear()
    main.main([])
    assert len(world.notion.posts) == 1


def test_expired_posting_is_not_added(world):
    world.jobs, world.pages = [job()], {"*": standard(HTML.replace("January 15, 2027", "December 1, 2026"))}
    assert main.main([]) == 0 and world.notion.posts == [] and world.sent == []


def test_unreadable_posting_is_still_added_and_retried(world):
    world.jobs, world.pages = [job()], {"*": Blocked("busy")}
    assert main.main([]) == 0
    added = _plain(world.notion.posts[0]["properties"])
    assert added["Role"] == "Software Developer Intern" and "which term" in added["Notes"]
    world.pages = {"*": standard()}
    main.main([])
    path, body = world.notion.posts[1]
    assert path == "/pages/new1" and "Responsibilities" in body["properties"] and "Role" not in body["properties"]


def test_pasted_link_is_filled_without_touching_what_you_typed(world):
    world.notion.pages["p"] = row("p", Role="My name for it", Status="To apply", **{"Posting link": "https://jobs.acme.com/dev/9"})
    world.pages = {"*": standard(HTML.replace("January 15, 2027", "December 30, 2026"))}
    assert main.main([]) == 0
    props = world.notion.posts[0][1]["properties"]
    assert "Role" not in props and "Status" not in props and props["Deadline"]["date"]["start"] == "2026-12-30"
    assert "Apply in 2 days (Dec 30)" in text(world)


def test_reminders_go_out_twice_only(world):
    world.notion.pages["p"] = row("p", Role="Dev", Company="Acme", Status="To apply", Deadline="2026-12-31", **{"About the role": "x", "Required documents": ["Transcript"]})
    world.notion.pages["done"] = row("done", Role="Old", Company="B", Status="Applied", Deadline="2026-12-29")
    world.notion.pages["oa"] = row("oa", Role="OA job", Company="C", Status="Online assessment", **{"OA due": "2026-12-29"})
    seen = []
    for d in (28, 28, 29, 30, 30, 31):
        world.today, world.sent[:] = date(2026, 12, d), []
        main.main([])
        seen.append(text(world))
    assert "Apply in 3 days" in seen[0] and "needs transcript" in seen[0] and "assessment due **tomorrow**" in seen[0] and "Old" not in seen[0]
    assert seen[1] == "" and seen[2] == "" and "Apply **tomorrow**" in seen[3] and seen[4] == "" and seen[5] == ""


def test_discord_failure_is_sent_next_time_and_never_prints_the_secret(world, capsys):
    world.jobs, world.pages, world.discord_status = [job(terms=["Summer 2027"])], {"*": standard()}, 500
    assert main.main([]) == 1
    assert "secret" not in capsys.readouterr().out.replace("DISCORD_WEBHOOK_URL secret", "")
    world.discord_status = 204
    assert main.main([]) == 0 and "1 new job" in text(world) and len(world.notion.posts) == 1


def test_notion_failure_midway_keeps_what_worked(world):
    world.jobs = [job(f"Software Developer {n}", url=f"https://a.com/jobs/{n}", terms=["Summer 2027"]) for n in ("Alpha", "Beta", "Gamma")]
    world.pages, world.notion.fail_after = {"*": standard()}, 1
    assert main.main([]) == 1 and "1 new job" in text(world)
    world.notion.fail_after = None
    assert main.main([]) == 0 and len(world.notion.posts) == 3


def test_short_link_to_a_job_you_applied_to(world, monkeypatch):
    world.notion.pages["a"] = row("a", Role="Data Analyst, Personal Banking", Company="RBC", Status="Applied", **{"Job ID": "R-0000194713"})
    world.jobs = [job("Analyst Intern", "Royal Bank of Canada", "https://go.vansh.nyc/2cK", terms=["Summer 2027"])]

    class Redirects(FakeWeb):
        def get(self, url):
            return SimpleNamespace(url=WD, text="", json=dict)
    monkeypatch.setattr(main, "Web", lambda wait: Redirects({}))
    assert main.main([]) == 0 and world.notion.posts == []


def test_blocked_rows_do_not_use_up_the_retries(world):
    for i in range(40):
        world.notion.pages[f"b{i}"] = row(f"b{i}", Role="x", Status="Found", **{"Posting link": f"https://busy.com/{i}"})
        world.pages[f"https://busy.com/{i}"] = Blocked("busy")
    world.notion.pages["ok"] = row("ok", Role="y", Status="Found", **{"Posting link": "https://jobs.acme.com/dev/9"})
    world.pages["https://jobs.acme.com/dev/9"] = standard()
    main.main([])
    assert world.notion.posts and world.notion.posts[0][0] == "/pages/ok"


def test_unopenable_short_link_that_looks_like_a_repeat(world):
    world.notion.pages["k"] = row("k", Role="Guidance, Navigation and Control (GNC) Software Intern (May 2027) (8 months)", Company="Kepler Communications", Status="Found", Location="Toronto", **{"About the role": "x"})
    world.jobs = [job("Guidance, Navigation and Control Software Intern", "Kepler Communications Inc.", "https://go.vansh.nyc/28w", terms=["Summer 2027"])]
    world.pages = {"*": Blocked("no")}
    main.main([])
    assert world.notion.posts == []


def test_dry_run_changes_nothing(world):
    world.jobs = [job()]
    assert main.main(["--dry-run"]) == 0
    assert world.notion.posts == [] and world.sent == [] and not main.STATE.exists()


def test_discord_text_is_safe_and_within_limits():
    msgs = discord.messages("t", ["x" * 300] * 40, 1)
    assert len(msgs) > 1 and all(len(m["embeds"][0]["description"]) <= 4096 for m in msgs)
    assert msgs[0]["allowed_mentions"] == {"parse": []}
    assert discord.link("a](http://evil)", "javascript:x").startswith("a\\]")
