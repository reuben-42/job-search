"""Send alerts to a Discord channel through its webhook."""
from __future__ import annotations

import re
import time

import requests

BLUE, ORANGE, RED = 0x3B82F6, 0xF59E0B, 0xEF4444
LIMIT = 3800                    # Discord allows 4096 per message body


def safe(text: str, size: int = 120) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    text = text if len(text) <= size else text[: size - 1].rstrip() + "…"
    return re.sub(r"([\\*_`~|\[\]<>])", r"\\\1", text)


def link(label: str, url: str, size: int = 120) -> str:
    usable = re.match(r"https?://\S+$", url or "")
    return f"[{safe(label, size)}]({url.replace(')', '%29').replace('(', '%28')})" if usable else safe(label, size)


def messages(title: str, lines: list[str], color: int) -> list[dict]:
    out, body = [], ""
    for line in lines:
        if len(body) + len(line) + 1 > LIMIT:
            out.append(body)
            body = ""
        body += line[:LIMIT - 1] + "\n"
    out.append(body)
    return [{"allowed_mentions": {"parse": []},
             "embeds": [{"title": title if i == 0 else f"{title} (continued)", "description": b, "color": color}]}
            for i, b in enumerate(out) if b.strip()]


def send(webhook: str, payloads: list[dict], post=requests.post, sleep=time.sleep) -> None:
    for payload in payloads:
        for _ in range(4):
            try:
                resp = post(webhook, json=payload, timeout=30)
            except requests.RequestException as exc:      # never print the address: it's a secret
                raise RuntimeError(f"couldn't reach Discord: {type(exc).__name__}") from None
            if resp.status_code != 429:
                break
            sleep(float(resp.headers.get("Retry-After") or 2) + 0.5)
        if resp.status_code >= 400:
            raise RuntimeError(f"Discord answered {resp.status_code}; check the DISCORD_WEBHOOK_URL secret")
        sleep(1)
