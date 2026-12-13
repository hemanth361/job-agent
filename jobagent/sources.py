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
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import quote

import requests

from jobagent.models import Job
from jobagent.scoring import location_blocked, mentions_india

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


# Company career pages, via the public JSON APIs their applicant tracking systems publish.

def parse_greenhouse(payload: dict, company: str) -> list[Job]:
    jobs = []
    for j in payload.get("jobs", []):
        location = (j.get("location") or {}).get("name") or ""
        jobs.append(Job(  # not the payload's `company_name`: that is the board's title, "Rubrik Job Board"
            source="Greenhouse", title=j["title"].strip(), company=company,
            url=j["absolute_url"],
            description=_text(html.unescape(j.get("content") or "")),  # the API escapes its HTML twice
            location=location, remote="remote" in location.lower(), posted_at=_dt(j.get("first_published")),
        ))
    return jobs


def parse_lever(payload: list[dict], company: str) -> list[Job]:
    jobs = []
    for j in payload:
        cats = j.get("categories") or {}
        location = "; ".join(cats.get("allLocations") or [cats.get("location") or ""])
        if j.get("country") == "IN" and not mentions_india(location):
            location = f"{location}, India".lstrip(", ")
        # Requirements live in `lists`, not in the description: without them skills can't be scored.
        sections = [f"{s.get('text', '')} {s.get('content', '')}" for s in j.get("lists") or []]
        pay = j.get("salaryRange") or {}
        yearly = pay.get("interval") == "per-year-salary"
        jobs.append(Job(
            source="Lever", title=j["text"].strip(), company=company, url=j["hostedUrl"],
            description=_text(" ".join([j.get("description") or "", *sections, j.get("additional") or ""])),
            location=location, remote=j.get("workplaceType") == "remote",
            salary_min=pay.get("min") if yearly else None, salary_max=pay.get("max") if yearly else None,
            currency=(pay.get("currency") or "") if yearly else "",
            posted_at=_dt(j["createdAt"] / 1000) if j.get("createdAt") else None,  # milliseconds
        ))
    return jobs


def parse_ashby(payload: dict, company: str) -> list[Job]:
    jobs = []
    for j in payload.get("jobs", []):
        if not j.get("isListed", True):
            continue
        places = [j.get("location") or "", *(s.get("location") or "" for s in j.get("secondaryLocations") or [])]
        components = (j.get("compensation") or {}).get("summaryComponents") or []
        pay = next((c for c in components
                    if c.get("compensationType") == "Salary" and c.get("interval") == "1 YEAR"), {})
        jobs.append(Job(
            source="Ashby", title=j["title"].strip(), company=company, url=j["jobUrl"],
            description=_text(j.get("descriptionHtml")), location="; ".join(p for p in places if p),
            remote=bool(j.get("isRemote")), salary_min=pay.get("minValue"), salary_max=pay.get("maxValue"),
            currency=pay.get("currencyCode") or "", posted_at=_dt(j.get("publishedAt")),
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


# ATS -> (board URL, query parameters, parser)
ATS: dict[str, tuple[str, dict, Callable[..., list[Job]]]] = {
    "greenhouse": ("https://boards-api.greenhouse.io/v1/boards/{}/jobs", {"content": "true"}, parse_greenhouse),
    "lever": ("https://api.lever.co/v0/postings/{}", {"mode": "json"}, parse_lever),
    "ashby": ("https://api.ashbyhq.com/posting-api/job-board/{}", {"includeCompensation": "true"}, parse_ashby),
}

# Companies that hire software QA/SDET or AI-evaluation engineers in India, or build eval tooling.
# Board id -> display name. Override with `preferences.boards` in the profile.
DEFAULT_BOARDS: dict[str, dict[str, str]] = {
    "greenhouse": {
        "aidashinc": "AiDASH", "bitwarden": "Bitwarden", "commvault": "Commvault", "fivetran": "Fivetran",
        "gitlab": "GitLab", "hackerrank": "HackerRank", "netskope": "Netskope", "newrelic": "New Relic",
        "okta": "Okta", "rubrik": "Rubrik", "sumologic": "Sumo Logic", "truecaller": "Truecaller",
        "zscaler": "Zscaler",
    },
    "lever": {
        "coupa": "Coupa", "cred": "CRED", "fampay": "FamPay", "gohighlevel": "HighLevel", "meesho": "Meesho",
        "mindtickle": "Mindtickle", "netomi": "Netomi", "neuron7": "Neuron7", "zeta": "Zeta",
    },
    "ashby": {
        "atlan": "Atlan", "bidgely-inc": "Bidgely", "braintrust": "Braintrust", "composio": "Composio",
        "langchain": "LangChain", "plane": "Plane", "sarvam": "Sarvam AI",
    },
}


def fetch_boards(boards: dict[str, dict[str, str]]) -> list[Job]:
    """Every open role on each company board. A board that fails is logged and skipped."""
    unknown = set(boards) - set(ATS)
    if unknown:  # a typo in the profile, not an outage: say so instead of silently finding nothing
        raise ValueError(f"unknown ATS in boards: {', '.join(sorted(unknown))}; use {', '.join(ATS)}")

    def one(target: tuple[str, str, str]) -> list[Job]:
        ats, slug, company = target
        url, params, parse = ATS[ats]
        try:
            return parse(_get(url.format(quote(slug, safe="")), **params), company)
        except Exception as exc:  # noqa: BLE001 - company moved ATS, or the API drifted
            log.warning("board %s/%s failed: %s", ats, slug, exc)
            return []

    targets = [(ats, slug, name) for ats, slugs in boards.items() for slug, name in (slugs or {}).items()]
    with ThreadPoolExecutor(max_workers=4) as pool:
        found = list(pool.map(one, targets))
    log.info("company boards: %d jobs from %d of %d boards", sum(map(len, found)), sum(map(bool, found)), len(targets))
    return [job for jobs in found for job in jobs]


def discover(queries: list[str], names: Iterable[str] | None = None,
             boards: dict[str, dict[str, str]] | None = None) -> list[Job]:
    """Fetch from every source and company board; one that is broken never stops the run."""
    jobs: list[Job] = []
    for name in names if names is not None else list(SOURCES):
        try:
            found = SOURCES[name](queries)
            log.info("%s: %d jobs", name, len(found))
            jobs += found
        except Exception as exc:  # noqa: BLE001 - network/API drift: log and continue
            log.warning("source %s failed: %s", name, exc)
    jobs += fetch_boards(DEFAULT_BOARDS if boards is None else boards)
    # Companies post one title once per city. Keep the copy he can take, not whichever came first.
    best: dict[str, Job] = {}
    for j in jobs:
        kept = best.get(j.key)
        if kept is None or (location_blocked(kept) and not location_blocked(j)):
            best[j.key] = j
    return list(best.values())
