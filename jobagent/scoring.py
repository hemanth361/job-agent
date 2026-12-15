"""Weighted 0-100 job score.

Weights (decided in the project brief): skills 40 · experience 20 · salary 15 ·
company 10 · location 10 · recency 5. Every component is 0..1 and explainable, so the
digest can say *why* a job scored what it did. Deterministic on purpose: scoring runs
on every job every day and must cost nothing; LLMs are spent on tailoring instead.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from jobagent import funding
from jobagent.models import Job

WEIGHTS = {"skills": 40, "experience": 20, "salary": 15, "company": 10, "location": 10, "recency": 5}

# Tech vocabulary used to measure overlap. Terms he lacks are included on purpose: a
# Java/Cypress/Appium-heavy posting should score lower than a Python/Playwright one.
# Short terms need \b: unanchored, "rag" matched "coverage" and "pact" matched "impact".
VOCAB: dict[str, tuple[str, ...]] = {
    "python": ("python",), "pytest": ("pytest",), "playwright": ("playwright",),
    "selenium": ("selenium", "webdriver"), "java": (r"\bjava(?![a-z])",), "testng": ("testng",),
    "rest api": ("rest api", "restful", r"api testing", r"api automation"),
    "rest assured": ("rest assured", "rest-assured", "restassured"), "postman": ("postman",),
    "contract testing": (r"\bpact\b", "contract test"), "sql": (r"\bsql\b", "postgres", "mysql", "mssql"),
    "jenkins": ("jenkins",), "gitlab ci": ("gitlab",), "github actions": ("github actions",),
    "docker": ("docker",), "kubernetes": ("kubernetes", r"\bk8s\b"), "gcp": (r"\bgcp\b", "google cloud"),
    "jmeter": ("jmeter",), "k6": (r"\bk6\b",), "performance testing": ("performance test", "load test"),
    "ci/cd": ("ci/cd", "continuous integration", r"\bci\b"), "linux": ("linux",), "bash": ("bash", "shell script"),
    "networking": (r"\btcp\b", r"\btls\b", r"\bhttp\b", "networking"), "iot": (r"\biot\b", "embedded", "firmware"),
    "llm evaluation": (
        r"\bllms?\b", r"\brag\b", r"\bgen ?ai\b", "generative ai", r"\bevals?\b",
        r"\b(?:ai|ml|model|agent) evaluat", r"\bevaluat\w+ (?:of )?(?:ai|ml|model|agent)s?\b"),
    # common asks he does not list
    "javascript": ("javascript", r"\bjs\b"), "typescript": ("typescript",), "cypress": ("cypress",),
    "appium": ("appium",), "mobile testing": ("mobile testing", r"\bios\b", r"\bandroid\b"),
    "c#": (r"\bc#", r"(?<!\w)\.net\b", r"\basp\.net\b", r"\bdotnet\b"),
    "go": (r"\bgolang\b",), "aws": (r"\baws\b",), "azure": ("azure",), "kotlin": ("kotlin",),
}
_VOCAB_RE = {k: [re.compile(p, re.I) for p in pats] for k, pats in VOCAB.items()}

ROLE_WORDS = re.compile(r"\b(sdet|qa|quality|test|testing|tester|automation|reliability|eval)", re.I)
TOO_SENIOR = re.compile(r"\b(principal|staff|head|director|vp|architect manager)\b", re.I)
TOO_JUNIOR = re.compile(r"\b(intern|internship|junior|fresher|trainee|entry[- ]level)\b", re.I)
YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:-|to)?\s*(?:\d{1,2}\s*)?(?:years|yrs)", re.I)
INDIA = re.compile(
    r"\b(india|ind|bangalore|bengaluru|hyderabad|pune|chennai|noida|gurgaon|gurugram|delhi|mumbai|kolkata|"
    r"ahmedabad|kochi|coimbatore|jaipur)\b", re.I)
OPEN_TO_INDIA = re.compile(r"\b(worldwide|anywhere|global|apac|asia)\b|^(?:fully |100% )?remote$", re.I)
VISA = re.compile(r"\b(visa sponsorship|sponsor\w* (?:\w+ ){0,3}visas?)\b", re.I)
NEGATED = re.compile(r"\b(no|not|cannot|unable|without|nor|neither)\b|n['’]t\b", re.I)


NON_SOFTWARE = re.compile(
    r"\b(supplier|manufactur\w*|mechanical|footwear|apparel|clinical|food|chemical|civil|welding|metallic|"
    r"construction|pharma\w*|medical device|customer quality|teaching|tutor)\b", re.I)
# Titles that share a word with QA but are other jobs.
OTHER_ROLE = re.compile(
    r"\b(site reliability|infrastructure reliability|database reliability|data reliability|sre|penetration|"
    r"security test\w*|ai trainer|manager|"
    r"(?:security|network|it|crm|gtm|marketing|experience)(?: and| &)? automation)\b",
    re.I)
# "Italian Audio Evaluations Specialist": paid annotation by native speakers, not engineering.
_LANGUAGE = (r"(?:arabic|bengali|chinese|dutch|english|french|german|hindi|italian|japanese|korean|mandarin|polish|"
             r"portuguese|russian|spanish|swedish|tamil|telugu|thai|turkish|ukrainian|vietnamese)")
LANGUAGE_GIG = re.compile(
    rf"\b{_LANGUAGE}\b.*\b(?:evaluat\w*|linguist\w*|annotat\w*)|"
    rf"\b(?:evaluat\w*|linguist\w*|annotat\w*)\b.*\b{_LANGUAGE}\b", re.I)
SOFTWARE_TITLE = re.compile(r"\b(sdet|qa|software|automation|test engineer|tester|eval\w*|reliability)\b", re.I)
SOFTWARE_TERMS = set(VOCAB) - {"networking", "iot", "mobile testing"}


def is_relevant(job: Job) -> bool:
    """Gate before scoring: a software QA/SDET/eval role, not manufacturing 'quality' or SRE."""
    if OTHER_ROLE.search(job.title) or LANGUAGE_GIG.search(job.title):
        return False
    if not ROLE_WORDS.search(job.title) or NON_SOFTWARE.search(job.title):
        return False
    return bool(SOFTWARE_TITLE.search(job.title)) or bool(
        detect_skills(f"{job.title} {job.description}") & SOFTWARE_TERMS)


def mentions_india(location: str) -> bool:
    return bool(INDIA.search(location or ""))


def offers_visa(text: str) -> bool:
    """True if a sentence offers visa sponsorship and isn't a refusal. Relocation help alone isn't a permit."""
    return any(VISA.search(s) and not NEGATED.search(s) for s in re.split(r"[.;!?\n]", text))


def location_blocked(job: Job) -> bool:
    """He needs work authorisation the job doesn't offer: remote within other countries, or on-site abroad."""
    loc = (job.location or "").strip()
    if not loc or mentions_india(loc):
        return False
    if job.remote:
        return not OPEN_TO_INDIA.search(loc)
    return not offers_visa(job.description)


def detect_skills(text: str) -> set[str]:
    return {k for k, pats in _VOCAB_RE.items() if any(p.search(text) for p in pats)}


def _skills(job: Job, have: set[str]) -> tuple[float, list[str]]:
    mentioned = detect_skills(f"{job.title} {job.description} {' '.join(job.tags)}")
    if not mentioned:
        return 0.5, []
    matched = sorted(mentioned & have)
    return len(matched) / len(mentioned), matched


def _experience(job: Job, years: float) -> float:
    if TOO_SENIOR.search(job.title):
        return 0.4
    if TOO_JUNIOR.search(job.title):
        return 0.3
    # "Architect (15+ Years)" in the title outranks any smaller number in the description.
    asks = [int(m) for m in YEARS.findall(job.title) or YEARS.findall(job.description) if 0 < int(m) < 30]
    if not asks:
        return 0.7
    need = min(asks)
    if need <= years:
        return 1.0 if need >= years - 3 else 0.8  # far below his level: likely under-levelled
    return 0.6 if need <= years + 2 else 0.2


def _salary(job: Job, min_usd: float) -> float:
    top = job.salary_max or job.salary_min
    if not top or job.currency not in ("USD", ""):
        return 0.6  # unknown: neutral-ish
    return 1.0 if top >= min_usd else 0.3


def _location(job: Job, cities: list[str]) -> float:
    loc = job.location or ""
    if job.remote:
        return 0.2 if location_blocked(job) else 1.0  # e.g. "US only"
    if any(c.lower() in loc.lower() for c in cities):
        return 0.8
    return 0.6 if mentions_india(loc) else 0.3


def _recency(job: Job, now: datetime) -> float:
    if not job.posted_at:
        return 0.5
    days = (now - job.posted_at).total_seconds() / 86400
    return 1.0 if days <= 2 else 0.7 if days <= 7 else 0.4 if days <= 30 else 0.1


def score(job: Job, profile: dict, now: datetime | None = None) -> Job:
    prefs = profile.get("preferences", {})
    now = now or datetime.now(timezone.utc)
    have = set(prefs.get("skill_keys") or [])
    skills, matched = _skills(job, have)
    boosts = {c.lower() for c in prefs.get("boost_companies", [])}
    job.funding = funding.signal(job.company, job.description, prefs.get("funding") or [], now.date())
    company = 1.0 if job.company.lower() in boosts else max(0.6, job.funding.strength if job.funding else 0)
    parts = {
        "skills": skills,
        "experience": _experience(job, float(prefs.get("years_experience", 5))),
        "salary": _salary(job, float(prefs.get("min_salary_usd", 30000))),
        "company": company,
        "location": _location(job, prefs.get("cities", [])),
        "recency": _recency(job, now),
    }
    job.score_breakdown = {k: round(v * WEIGHTS[k], 1) for k, v in parts.items()}
    job.score = round(sum(job.score_breakdown.values()), 1)
    if location_blocked(job):  # hard cap: never tailor for a role he can't legally take
        job.score = min(job.score, 50.0)
        job.score_breakdown["location_blocked"] = 1
    job.matched_skills = matched
    return job
