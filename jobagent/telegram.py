"""Telegram daily digest: a short summary of today's run, sent to your own chat through a bot.

    export TELEGRAM_BOT_TOKEN=123456:ABC...   # from @BotFather
    export TELEGRAM_CHAT_ID=987654321         # your chat with the bot
    python -m jobagent run ... --telegram
    python -m jobagent worker ... --telegram  # digest after each run, an alert when a day's retries run out
    python -m jobagent notify out/2026-12-20/digest.json [--dry-run]   # resend, or preview

The message carries what is already public (job titles, companies, links, scores) and the counts;
never resume text, drafts or file paths. Delivery is one-way: the bot reads nothing and applies nowhere.
"""
from __future__ import annotations

import html
import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import requests

log = logging.getLogger(__name__)
API = "https://api.telegram.org"
MAX_CHARS = 4096  # Telegram's limit per message
MAX_JOBS = 10
TITLE_CHARS = 100


class TelegramError(RuntimeError):
    pass


def _esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def _link(title: str, url: str) -> str:
    title = title if len(title) <= TITLE_CHARS else title[: TITLE_CHARS - 1] + "…"
    if url.startswith(("https://", "http://")):
        return f'<a href="{_esc(url)}">{_esc(title)}</a>'
    return _esc(title)  # a placeholder or odd URL is shown as plain text, never as a link


def format_digest(d: dict) -> str:
    """HTML message for Telegram from the digest.json the pipeline writes."""
    tailor_at, priority_at = d["tailor_at"], d["priority_at"]
    lines = [f"<b>Job digest {_esc(d['date'])}</b>",
             f"Found {d['found']} · relevant &amp; new {d['relevant']} · ≥{tailor_at:g}: {d['n_tailor']} · "
             f"≥{priority_at:g}: {d['n_priority']}", ""]
    top = [j for j in d["jobs"] if j["score"] >= tailor_at]
    if top:
        for j in top[:MAX_JOBS]:
            star = "⭐ " if j["score"] >= priority_at else ""
            lines.append(f"{star}<b>{j['score']:g}</b> {_link(j['title'], j['url'])} · {_esc(j['company'])} · "
                         f"{_esc(j['location'])}")
        if len(top) > MAX_JOBS:
            lines.append(f"…and {len(top) - MAX_JOBS} more in digest.md")
    elif d["jobs"]:
        lines.append(f"Nothing new at ≥{tailor_at:g} today. Best of the rest:")
        lines += [f"{j['score']:g} {_link(j['title'], j['url'])} · {_esc(j['company'])}" for j in d["jobs"][:3]]
    else:
        lines.append("Nothing new today.")
    extras = [f"{label}: {d[key]}" for key, label in (("funded", "funding signals"),
                                                      ("fact_guard", "fact-guard reverts"),
                                                      ("skill_gaps", "jobs with skill gaps")) if d.get(key)]
    if extras:
        lines += ["", " · ".join(extras).capitalize() + " (details in digest.md)"]
    lines += ["", "Resumes and drafts are on disk. Apply yourself; nothing is sent for you."]
    return "\n".join(lines)


def format_alert(failures: int, error: str, next_try: str) -> str:
    return (f"<b>job-agent: today's run failed {failures} times</b>\n"
            f"Last error: <code>{_esc(error[:500])}</code>\n"
            f"No more retries today; next try {_esc(next_try)}.")


def split(text: str, limit: int = MAX_CHARS) -> list[str]:
    """Split at line ends so no HTML tag is cut; every line we build is far below the limit."""
    parts, cur = [], ""
    for line in text.split("\n"):
        if len(line) > limit:
            raise ValueError(f"a single line of {len(line)} characters exceeds Telegram's {limit}")
        candidate = f"{cur}\n{line}" if cur else line
        if len(candidate) > limit:
            parts.append(cur)
            candidate = line
        cur = candidate
    if cur:
        parts.append(cur)
    return parts


@dataclass
class Telegram:
    token: str
    chat_id: str
    post: Callable[..., requests.Response] = field(default=requests.post, repr=False)
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)
    attempts: int = 3
    max_wait: float = 60.0

    def __repr__(self) -> str:  # never print the token
        return f"Telegram(chat_id={self.chat_id!r})"

    @classmethod
    def from_env(cls, env=os.environ) -> Telegram | None:
        token, chat = env.get("TELEGRAM_BOT_TOKEN", "").strip(), env.get("TELEGRAM_CHAT_ID", "").strip()
        return cls(token, chat) if token and chat else None

    def _redact(self, text: str) -> str:
        return text.replace(self.token, "<token>") if self.token else text

    def send(self, text: str) -> int:
        """Send text (split if long). Returns the number of messages sent; raises TelegramError."""
        parts = split(text)
        for part in parts:
            self._send_one(part)
        return len(parts)

    def _send_one(self, text: str) -> None:
        url = f"{API}/bot{self.token}/sendMessage"
        body = {"chat_id": self.chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
        last = ""
        for attempt in range(1, self.attempts + 1):
            try:
                resp = self.post(url, json=body, timeout=15)
            except requests.RequestException as err:  # the URL holds the token: redact before it reaches a log
                last, wait = self._redact(f"{type(err).__name__}: {err}"), 2.0 * attempt
            else:
                if resp.status_code == 200:
                    return
                try:
                    payload = resp.json()
                except ValueError:
                    payload = {}
                desc = self._redact(str(payload.get("description") or resp.text[:200]))
                last = f"HTTP {resp.status_code}: {desc}"
                if resp.status_code == 429:
                    wait = float((payload.get("parameters") or {}).get("retry_after", 5))
                elif resp.status_code >= 500:
                    wait = 2.0 * attempt
                else:  # bad token, unknown chat, bad HTML: retrying won't help
                    raise TelegramError(last)
            if attempt < self.attempts:
                if wait > self.max_wait:
                    raise TelegramError(f"{last} (asked to wait {wait:g} s; not waiting that long)")
                log.warning("telegram: %s; retry %d/%d in %g s", last, attempt, self.attempts - 1, wait)
                self.sleep(wait)
        raise TelegramError(f"gave up after {self.attempts} attempts: {last}")


def send_digest(client: Telegram, digest_json: Path) -> int:
    return client.send(format_digest(json.loads(digest_json.read_text(encoding="utf-8"))))
