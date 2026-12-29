"""Small, polite web client: waits between requests to the same site and stops at a site that says no."""
from __future__ import annotations

import time
from urllib.parse import urlsplit

import requests

MAX_BYTES = 25_000_000


class Blocked(Exception):
    """The site is limiting us; try again on a later run."""


class Web:
    def __init__(self, wait: float, sleep=time.sleep, clock=time.monotonic):
        self.wait, self.sleep, self.clock = wait, sleep, clock
        self.last: dict[str, float] = {}
        self.blocked: set[str] = set()
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "Mozilla/5.0 (compatible; personal-job-tracker/1.0)"

    def get(self, url: str, again: bool = True) -> requests.Response:
        host = urlsplit(url).netloc.lower()
        if urlsplit(url).scheme not in ("http", "https"):
            raise ValueError("not a web link")
        if host in self.blocked:
            raise Blocked(host)
        gap = self.wait - (self.clock() - self.last.get(host, -1e9))
        if gap > 0:
            self.sleep(gap)
        try:
            with self.session.get(url, timeout=30, stream=True) as resp:
                wait = resp.headers.get("Retry-After", "")
                if resp.status_code == 429 and again and wait.isdigit() and int(wait) <= 90:
                    self.sleep(int(wait) + 1)           # the site told us when to come back
                    return self.get(url, again=False)
                if resp.status_code in (403, 429):
                    self.blocked.add(host)
                    raise Blocked(f"{host} answered {resp.status_code}")
                resp.raise_for_status()
                body = b""
                for chunk in resp.iter_content(65536):
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise ValueError("page too large")
                resp._content = body
                if "charset" not in resp.headers.get("content-type", "").lower():
                    resp.encoding = "utf-8"
                return resp
        finally:
            self.last[host] = self.clock()
