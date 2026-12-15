"""Funding signal: rank companies with fresh money a little higher.

A recently funded company is hiring, has budget, and moves fast on offers. The signal
comes from two places, both explainable in the digest:

1. The posting itself. Companies say it in their "About us": "We've raised $460M",
   "Backed by Y Combinator and Index Ventures". Only first-person claims count, so a
   fintech that *helps* startups raise money isn't read as funded, and "backed by
   20 patents" isn't an investor.
2. The profile: ``preferences.funding`` lists rounds you read about elsewhere, with a
   date, so they stop counting once they're old.

No news scraping and no paid data APIs: every signal is a sentence you can check.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime

# A raise this old says nothing about today's hiring budget.
FRESH_MONTHS = 18

# Weight on the 0..1 company component (company is 10 of the 100 points).
STRENGTH = {"raised": 1.0, "backed": 0.8}

_SENTENCES = re.compile(r"(?<=[.!?])\s+|\n+")
_WE = r"(?:we|we've|we have|(?:has|have)(?: recently| just)?|recently|just)"
_RAISE_VERB = r"(?:raised|closed|secured|completed|announced)"
# An amount needs a currency: "closed 2 million tickets" is not a raise.
_MONEY = (r"(?:[$€£₹]\s?\d|\b(?:usd|inr|eur|rs\.?)\s?\d|\b\d+(?:\.\d+)?\s?crores?\b|\bseries [a-f]\b|"
          r"\bseed\b|\bfunding\b|\binvestment\b)")
RAISED = re.compile(rf"\b{_WE}\s+(?:\w+\s+){{0,2}}{_RAISE_VERB}\b.*{_MONEY}", re.I)
ROUND_FUNDED = re.compile(r"\b(?:seed|series [a-f])[- ](?:funded|backed|stage)\b|"
                          r"\b(?:fresh off|following) (?:a|our|its) (?:\$\S+ )?(?:seed|series [a-f])\b", re.I)
_INVESTOR = (r"(?:investors?|vcs?|venture\w*|capital|partners|combinator|accel|sequoia|peak xv|"
             r"lightspeed|a16z|andreessen|angels?|funds?)")
BACKED = re.compile(rf"\b(?:backed|funded) by\b.*\b{_INVESTOR}\b|\b(?:vc|venture)[- ]backed\b", re.I)
# Ways a sentence can mention money without the company having raised it.
NOT_US = re.compile(r"\b(?:help(?:s|ing)?|enabl\w*|our (?:customers|clients))\b[^.]{0,40}"
                    r"\b(?:rais\w*|fundrais\w*|investors)\b", re.I)
YEAR = re.compile(r"\b(20[0-3]\d)\b")


@dataclass(frozen=True)
class Funding:
    kind: str        # "raised" or "backed"
    evidence: str    # the sentence or profile entry it came from
    source: str      # "posting" or "profile"

    @property
    def strength(self) -> float:
        return STRENGTH[self.kind]


def _stale(sentence: str, today: date) -> bool:
    """A sentence whose newest year is too old ("In 2019 we raised a seed round") is history, not news."""
    years = [int(y) for y in YEAR.findall(sentence)]
    return bool(years) and (today.year - max(years)) * 12 + today.month > FRESH_MONTHS + 12


def _clip(s: str, n: int = 200) -> str:
    return s if len(s) <= n else s[:n].rsplit(" ", 1)[0] + " …"


def from_text(text: str, today: date) -> Funding | None:
    """Strongest fresh funding claim the company makes about itself in the posting."""
    best: Funding | None = None
    for sentence in _SENTENCES.split(text or ""):
        s = " ".join(sentence.split())
        if len(s) > 400 or NOT_US.search(s) or _stale(s, today):
            continue
        if RAISED.search(s) or ROUND_FUNDED.search(s):
            return Funding("raised", _clip(s), "posting")
        if best is None and BACKED.search(s):
            best = Funding("backed", _clip(s), "posting")
    return best


def _parse_month(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    m = re.fullmatch(r"\s*(\d{4})-(\d{1,2})(?:-\d{1,2})?\s*", str(value or ""))
    return date(int(m.group(1)), int(m.group(2)), 1) if m and 1 <= int(m.group(2)) <= 12 else None


def from_profile(company: str, entries: list[dict], today: date) -> Funding | None:
    """A round listed in preferences.funding, if it's for this company and recent enough."""
    for e in entries or []:
        if str(e.get("company", "")).strip().lower() != company.strip().lower():
            continue
        when = _parse_month(e.get("date"))
        if when is None:
            continue  # an undated entry would boost forever; ignore it instead of guessing
        age = (today.year - when.year) * 12 + today.month - when.month
        if 0 <= age <= FRESH_MONTHS:
            label = " ".join(str(e[k]) for k in ("round", "amount") if e.get(k)) or "funding"
            return Funding("raised", f"{label}, {when:%b %Y}", "profile")
    return None


def signal(company: str, description: str, entries: list[dict], today: date) -> Funding | None:
    """Profile entries win: they're dated, so they're the more reliable of the two."""
    return from_profile(company, entries, today) or from_text(description, today)
