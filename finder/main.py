"""python -m finder.main [--dry-run] [--test-alert]"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from . import details, discord, lists, rules
from .match import Matcher, clean_url
from .notion import NEW_STATUS, Notion, NotionError, Row
from .web import Blocked, Web

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "state.json"
OPEN = (NEW_STATUS, "To apply")


def load_state() -> dict:
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    for key, empty in (("added", {}), ("reminded", {}), ("tries", {}), ("unsent", [])):
        state.setdefault(key, empty)
    return state


def save_state(state: dict) -> None:
    STATE.write_text(json.dumps(state, indent=1, sort_keys=True, ensure_ascii=False) + "\n")


def day(d: date) -> str:
    return f"{d:%b} {d.day}"


def known_jobs(rows: list[Row], state: dict, cfg: dict) -> Matcher:
    known = Matcher(cfg["company_aliases"])
    for r in rows:
        label = "" if r["Status"] in (*OPEN, "Not applying", "") else "applied"
        known.add(r["Company"], r["Role"], r["Posting link"], r["Job ID"], [r["Location"]], label)
    known.urls |= set(state["added"])       # so a row you deleted doesn't come back
    return known


def job_line(item: dict) -> str:
    bits = [discord.safe(item["company"], 60)]
    if item.get("place"):
        bits.append(discord.safe(item["place"], 50))
    bits.append(f"**due {item['due']}**" if item.get("due") else
                "no deadline listed" if item.get("read", True) else "couldn't open the posting, so check its deadline")
    if item.get("documents"):
        bits.append("needs " + ", ".join(item["documents"]).lower())
    return f"• {discord.link(item['title'], item['url'])}\n  {' · '.join(bits)}"


def add_new(jobs, notion, web, state, cfg, known, today) -> None:
    boards: dict = {}
    for job in jobs:
        listed_url = job.url
        info = None
        try:
            if "go.vansh.nyc" in job.url:                       # a redirect: find the real link first
                real = web.get(job.url).url
                if "go.vansh.nyc" not in real:
                    if known.find(job.company, "", real, job.locations, how="id"):
                        state["added"][clean_url(listed_url)] = today.isoformat()
                        continue
                    job.url = real
            info = details.read_posting(job.url, web, boards, today)
        except Blocked as exc:
            print(f"  blocked, will retry later: {exc}")
            if "go.vansh.nyc" in job.url and known.probably_have(job.company, job.title):
                continue
        except Exception as exc:
            print(f"  couldn't read {job.company} / {job.title}: {type(exc).__name__}")
        if info and (info.deadline and info.deadline < today
                     or not rules.term_ok(job.terms, info.title, cfg["target_year"])):
            print(f"  skipped (deadline passed or different term): {job.company} / {job.title}")
            state["added"][clean_url(listed_url)] = state["added"][clean_url(job.url)] = today.isoformat()
            continue
        stated = job.terms or rules.says_target_summer(f"{job.title} . {rules.link_words(job.url)}", cfg["target_year"])
        if not stated and not (info and info.term):
            info = info or details.Details()
            info.notes.append("The posting doesn't clearly say which term this is for. Check it's Summer.")
        if info:
            if close := known.similar_applied(job.company, job.title):
                info.notes.append(f'Similar to one you applied to: "{close}".')
            if "indigenous" in rules.link_words(job.url).lower():
                info.notes.append("The link says this posting is for Indigenous applicants. Check before applying.")
        row = notion.add(job, info)
        known.add(job.company, job.title, job.url, places=job.locations)
        if info and info.title:
            known.add(job.company, info.title, job.url, places=job.locations)
        state["added"][clean_url(listed_url)] = state["added"][clean_url(job.url)] = today.isoformat()
        state["unsent"].append({
            "title": info.title if info and info.title else job.title, "company": job.company, "url": row.link or job.url,
            "place": job.locations[0].replace(", Canada", "") if job.locations else "",
            "due": day(info.deadline) if info and info.deadline else "",
            "sort": info.deadline.isoformat() if info and info.deadline else "9999",
            "documents": info.documents if info else [], "read": bool(info and info.full_text)})
        save_state(state)                                       # nothing is lost if a later step fails


def refill(rows, notion, web, state, cfg, today) -> int:
    """Fill rows that only have a link: ones you pasted, and ones a site blocked earlier."""
    todo = [r for r in rows if r["Status"] in OPEN and r["Posting link"] and not r["Responsibilities"]
            and not r["About the role"] and not r["Basic qualifications"]
            and state["tries"].get(r.id, 0) < cfg["max_refill_attempts"]]
    filled, opened, boards = 0, 0, {}
    for r in todo:
        if opened >= cfg["max_refills_per_run"]:
            break
        try:
            info = details.read_posting(r["Posting link"], web, boards, today)
        except Blocked:
            continue                                            # doesn't count as a try
        except Exception as exc:
            print(f"  couldn't read {r['Posting link'][:80]}: {type(exc).__name__}")
            info = None
        opened += 1
        state["tries"][r.id] = state["tries"].get(r.id, 0) + 1
        if info and notion.fill_blanks(r, info):
            filled += 1
            if info.deadline and not r["Deadline"]:
                r.values["Deadline"] = info.deadline.isoformat()
            for k, v in (("Role", info.title), ("Company", info.company), ("Required documents", info.documents)):
                r.values[k] = r[k] or v
    return filled


def reminders(rows, state, cfg, today) -> tuple[list[str], list[str], list[str]]:
    """(lines for jobs you chose, lines for jobs you haven't looked at, keys to remember once sent)"""
    chosen, unseen, keys = [], [], []

    def due(row, column, tag):
        try:
            when = date.fromisoformat(str(row[column])[:10])
        except ValueError:
            return None
        left = (when - today).days
        if not 0 <= left <= cfg["deadline_alert_days"]:
            return None
        stage = "last" if left <= cfg["last_call_days"] else "first"
        key = f"{row.id}:{tag}:{when}:{stage}"
        if key in state["reminded"]:
            return None
        keys.append(key)
        return left, "**today**" if left == 0 else "**tomorrow**" if left == 1 else f"in {left} days ({day(when)})"

    found = []
    for r in rows:
        name = f"{discord.link(r['Role'] or 'Untitled job', r.link)}, {discord.safe(r['Company'], 60)}"
        if r["Status"] in OPEN and (d := due(r, "Deadline", "apply")):
            docs = f"\n  needs {', '.join(r['Required documents']).lower()}" if r["Required documents"] else ""
            found.append((d[0], r["Status"] == "To apply", f"• Apply {d[1]}: {name}{docs}"))
        if (r["Online assessment"] == "To do" or r["Status"] == "Online assessment") and r["Online assessment"] != "Done" \
                and (d := due(r, "OA due", "oa")):
            found.append((d[0], True, f"• Online assessment due {d[1]}: {name}"))
    for _, mine, line in sorted(found, key=lambda x: x[0]):
        (chosen if mine else unseen).append(line)
    return chosen, unseen, keys


def alerts(state, chosen, unseen, failed, cfg) -> list[dict]:
    out = []
    if chosen:
        out += discord.messages("⏰ Deadlines coming up", chosen, discord.RED)
    if unseen:
        cap = cfg["max_jobs_in_alert"]
        more = [f"…and {len(unseen) - cap} more in your tracker."] if len(unseen) > cap else []
        out += discord.messages("Closing soon, and you haven't looked at these yet", unseen[:cap] + more, discord.ORANGE)
    if new := state["unsent"]:
        cap = cfg["max_jobs_in_alert"]
        shown = sorted(new, key=lambda i: i["sort"])[:cap]
        more = [f"…and {len(new) - cap} more in your tracker, under New finds."] if len(new) > cap else []
        out += discord.messages(f"{len(new)} new job{'s' if len(new) != 1 else ''}", [job_line(i) for i in shown] + more, discord.BLUE)
    if failed and out:
        out += discord.messages("Couldn't read every list this time", [f"• {discord.safe(f)}" for f in failed], discord.ORANGE)
    return out


def check(links: list[str], web, today: date) -> None:
    for url in links:
        print(f"\n=== {url[:150]}")
        try:
            d = details.read_posting(url, web, {}, today)
        except Exception as exc:
            print(f"couldn't open it: {type(exc).__name__}: {str(exc)[:200]}")
            continue
        if not d:
            print("opened it, but found nothing readable")
            continue
        print(f"{d.title} | deadline {d.deadline} | pay {d.pay} | term {d.term} | needs {d.documents} | {d.notes}")
        for part in ("about", "responsibilities", "basic", "preferred"):
            text = getattr(d, part)
            print(f"  {part} ({len(text)}): {text[:160]!r}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="show what would happen; change and send nothing")
    ap.add_argument("--test-alert", action="store_true", help="only send a hello message to Discord")
    ap.add_argument("--check", metavar="LINKS", help="show what can be read from these postings (separated by spaces)")
    opts = ap.parse_args(argv)
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    today = datetime.now(ZoneInfo(cfg["timezone"])).date()
    token, webhook = os.environ.get("NOTION_TOKEN", "").strip(), os.environ.get("DISCORD_WEBHOOK_URL", "").strip()

    if opts.check is not None:
        check(opts.check.split(), Web(cfg["seconds_between_requests"]), today)
        return 0
    if opts.test_alert:
        if not webhook:
            print("DISCORD_WEBHOOK_URL isn't set.")
            return 1
        discord.send(webhook, discord.messages("Job finder is connected", ["Alerts will show up here."], discord.BLUE))
        print("Test message sent.")
        return 0
    if not opts.dry_run and not (token and webhook):
        print("NOTION_TOKEN and DISCORD_WEBHOOK_URL both need to be set as GitHub secrets.")
        return 1

    state = load_state()
    web = Web(cfg["seconds_between_requests"])
    notion, rows = None, []
    if token:
        notion = Notion(token, cfg["notion_database_id"])
        notion.open()
        rows = notion.rows()
        print(f"Tracker: {len(rows)} rows")
    else:
        print("No NOTION_TOKEN, so this dry run can't skip jobs already in your tracker.")

    print("Reading job lists")
    jobs, failed = lists.read_all(cfg, web.get, today)
    known = known_jobs(rows, state, cfg)
    picked, reasons = rules.choose(jobs, cfg, known)
    print(f"New jobs that fit: {len(picked)}")
    for why, n in sorted(reasons.items(), key=lambda x: -x[1]):
        print(f"  skipped {n}: {why}")
    if opts.dry_run:
        for j in picked:
            print(f"  + {j.company} | {j.title} | {'; '.join(j.locations[:2])} | {j.url}")
        chosen, unseen, _ = reminders(rows, state, cfg, today)
        print(f"Deadline reminders that would go out: {len(chosen) + len(unseen)}")
        print("Dry run: nothing was added or sent.")
        return 1 if not jobs else 0

    code = 0
    try:
        print(f"Filled in {refill(rows, notion, web, state, cfg, today)} rows that were missing details")
        add_new(picked, notion, web, state, cfg, known, today)
    except NotionError as exc:                                  # still send alerts for what did work
        print(f"::error::{exc}")
        code = 1
    chosen, unseen, keys = reminders(rows, state, cfg, today)
    payloads = alerts(state, chosen, unseen, failed, cfg)
    if not jobs:
        payloads += discord.messages("Job finder has a problem", ["None of the job lists could be read this run."], discord.RED)
        code = 1
    try:
        discord.send(webhook, payloads)
        state["unsent"] = []
        state["reminded"].update({k: today.isoformat() for k in keys})
        print(f"Sent {len(payloads)} Discord messages")
    except RuntimeError as exc:                                 # kept in state, so they go out next run
        print(f"::error::{exc}")
        code = 1
    state["last_run"] = today.isoformat()
    save_state(state)
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except NotionError as exc:
        print(f"::error::{exc}")
        sys.exit(1)
