"""Job sources. Each one turns a public API payload into `Job` objects.

Only official public APIs/feeds are used here: no logged-in scraping, no CAPTCHA
bypass. Each board's terms ask for attribution, so every Job keeps its original URL
and `source` name, and the digest links back to it.

Parsers are pure functions (payload -> list[Job]) so they are unit-tested against
recorded fixtures without network access.
"""
from __future__ import annotations

import html
import logging
import re
from collections.abc import Callable, Iterable
from datetime import datetime, timezone

import requests

from jobagent.models import Job

log = logging.getLogger(__name__)
UA = "jobagent/0.1 (+https://github.com/hemanth361/job-agent)"
_TAG = re.compile(r"<[^>]*(?:>|$)")  # also strips a tag cut off at the end


def _text(s: str | None) -> str:
    return html.unescape(_TAG.sub(" ", s or "")).replace("\xa0", " ").strip()


def _dt(value) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


# ---- parsers ---------------------------------------------------------------------------

def parse_remoteok(payload: list[dict]) -> list[Job]:
    jobs = []
    for item in payload:
        if "position" not in item:  # first element is the API legal notice
            continue
        jobs.append(Job(
            source="RemoteOK", title=item["position"], company=item.get("company", ""),
            url=item.get("url") or f"https://remoteok.com/remote-jobs/{item.get('id')}",
            description=_text(item.get("description")), location=item.get("location") or "Remote",
            remote=True, tags=[t.lower() for t in item.get("tags") or []],
            salary_min=item.get("salary_min") or None, salary_max=item.get("salary_max") or None,
            currency="USD" if item.get("salary_min") else "", posted_at=_dt(item.get("epoch") or item.get("date")),
        ))
    return jobs


def parse_remotive(payload: dict) -> list[Job]:
    return [Job(
        source="Remotive", title=j["title"], company=j.get("company_name", ""), url=j["url"],
        description=_text(j.get("description")), location=j.get("candidate_required_location") or "Remote",
        remote=True, tags=[t.lower() for t in j.get("tags") or []], posted_at=_dt(j.get("publication_date")),
    ) for j in payload.get("jobs", [])]


def parse_himalayas(payload: dict) -> list[Job]:
    jobs = []
    for j in payload.get("jobs", []):
        restrictions = j.get("locationRestrictions") or []
        jobs.append(Job(
            source="Himalayas", title=j["title"], company=j.get("companyName", ""),
            url=j.get("applicationLink") or f"https://himalayas.app/companies/{j.get('companySlug')}/jobs",
            description=_text(j.get("description") or j.get("excerpt")),
            location=", ".join(restrictions) if restrictions else "Remote (worldwide)", remote=True,
            tags=[c.lower() for c in j.get("categories") or []],
            salary_min=j.get("minSalary") or None, salary_max=j.get("maxSalary") or None,
            currency=j.get("currency") or "", posted_at=_dt(j.get("pubDate")),
        ))
    return jobs


# ---- fetchers --------------------------------------------------------------------------

def _get(url: str, **params):
    r = requests.get(url, params=params, headers={"User-Agent": UA}, timeout=20)
    r.raise_for_status()
    return r.json()


def fetch_remoteok(queries: Iterable[str]) -> list[Job]:
    return parse_remoteok(_get("https://remoteok.com/api"))  # one call; filtered later


def fetch_remotive(queries: Iterable[str]) -> list[Job]:
    # Remotive asks for at most a few calls a day: one per query, run once daily.
    out: list[Job] = []
    for q in queries:
        out += parse_remotive(_get("https://remotive.com/api/remote-jobs", search=q))
    return out


def fetch_himalayas(queries: Iterable[str]) -> list[Job]:
    out: list[Job] = []
    for q in queries:
        out += parse_himalayas(_get("https://himalayas.app/jobs/api/search", q=q))
    return out


SOURCES: dict[str, Callable[[Iterable[str]], list[Job]]] = {
    "remoteok": fetch_remoteok,
    "remotive": fetch_remotive,
    "himalayas": fetch_himalayas,
}


def discover(queries: list[str], names: Iterable[str] | None = None) -> list[Job]:
    """Fetch from every source; one broken source never stops the run."""
    jobs: list[Job] = []
    for name in names if names is not None else list(SOURCES):
        try:
            found = SOURCES[name](queries)
            log.info("%s: %d jobs", name, len(found))
            jobs += found
        except Exception as exc:  # noqa: BLE001 - network/API drift: log and continue
            log.warning("source %s failed: %s", name, exc)
    seen, unique = set(), []
    for j in jobs:
        if j.key not in seen:
            seen.add(j.key)
            unique.append(j)
    return unique
