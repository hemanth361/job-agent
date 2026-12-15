"""Funding signal: what counts as a company saying it has money, and how much it moves the score."""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from jobagent import funding, scoring
from jobagent.models import Job
from jobagent.pipeline import load_profile, run

EXAMPLE = Path(__file__).parent.parent / "profile.example.yaml"
TODAY = date(2026, 12, 15)
NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)


def job(**kw) -> Job:
    base = dict(source="test", title="Senior SDET", company="Acme", url="https://x/1",
                description="Python, Pytest and Playwright. REST API testing. 5+ years.",
                location="Remote (worldwide)", remote=True, posted_at=NOW - timedelta(days=1))
    return Job(**{**base, **kw})


# Sentences from postings seen in the 2026-12-15 live run, plus the cases they suggested.
@pytest.mark.parametrize("text,kind", [
    ("We've raised $460M to date, with our most recent funding round valuing the company at $3B.", "raised"),
    ("YipitData is the leading research firm and most recently raised $475M from The Carlyle Group.", "raised"),
    ("The company has recently closed a $40M Series B led by Accel.", "raised"),
    ("We are a Series A funded startup building test infrastructure.", "raised"),
    ("Fresh off our $12M seed, we're hiring our first SDET.", "raised"),
    ("In 2026 we secured ₹120 crore in funding.", "raised"),
    ("Backed by WndrCo, Y Combinator, and Index Ventures, we help enterprises drive efficiency.", "backed"),
    ("Sarvam is backed by Lightspeed, Peak XV, and Khosla Ventures.", "backed"),
    ("Backed by top Silicon Valley VCs and strategic angel investors.", "backed"),
    ("We're a VC-backed team of 40.", "backed"),
])
def test_company_claims_are_read(text, kind):
    f = funding.from_text(f"About us. {text} You will own our test strategy.", TODAY)
    assert f is not None and f.kind == kind and f.source == "posting"
    assert f.evidence in text  # the digest quotes the sentence, never a paraphrase


def test_long_evidence_is_cut_at_a_word():
    f = funding.from_text("We've raised a $20M Series A " + "and more words " * 12, TODAY)
    assert len(f.evidence) <= 202 and f.evidence.endswith(" …") and f.evidence[:-2].endswith(("and", "more", "words"))


@pytest.mark.parametrize("text", [
    "Bidgely's platform is connected to 50M+ meters and is backed by over 20 patents.",   # not investors
    "Our customers have raised over $1B in funding using our platform.",                 # their money, not ours
    "We've helped 300 startups that raised a seed round with our cap-table tools.",
    "Prices were raised to $49 per seat.",                                               # "we" inside "were"
    "We announced a new round of hiring across the test team.",                          # not a funding round
    "We have closed 2 million support tickets.",                                         # no raise verb + money
    "In 2019 we raised a $5M seed round.",                                               # too old to mean budget
    "Manage the test budget and report quality metrics to investors.",
])
def test_non_claims_are_ignored(text):
    assert funding.from_text(text, TODAY) is None


def test_raised_beats_backed_in_the_same_posting():
    text = "Backed by Sequoia. We've raised a $30M Series B this year."
    assert funding.from_text(text, TODAY).kind == "raised"


def test_staleness_uses_the_newest_year_in_the_sentence():
    assert funding.from_text("Backed by Norwest since 2023 and Insight Partners since 2026.", TODAY)
    assert funding.from_text("Backed by Norwest Venture Partners since 2023.", TODAY) is None
    assert funding.from_text("In 2025 we raised a $10M Series A.", TODAY)  # 12 months old: still fresh


@pytest.mark.parametrize("entry,fresh", [
    ({"company": "acme", "round": "Series B", "amount": "$40M", "date": "2026-06"}, True),  # case-insensitive
    ({"company": "Acme", "round": "Seed", "date": "2025-06"}, True),                         # 18 months
    ({"company": "Acme", "round": "Seed", "date": "2025-05"}, False),                        # 19 months
    ({"company": "Acme", "round": "Seed", "date": date(2026, 1, 1)}, True),                  # YAML gives a date
    ({"company": "Acme", "round": "Seed"}, False),                                           # undated: never
    ({"company": "Acme", "round": "Seed", "date": "soon"}, False),
    ({"company": "Acme", "round": "Seed", "date": "2027-03"}, False),                        # future: a typo
    ({"company": "Other", "round": "Seed", "date": "2026-06"}, False),
])
def test_profile_entries_count_while_fresh(entry, fresh):
    f = funding.from_profile("Acme", [entry], TODAY)
    assert (f is not None) is fresh
    if fresh:
        assert f.source == "profile" and f.kind == "raised"


def test_profile_entry_is_preferred_and_labelled():
    f = funding.signal("Acme", "Backed by Sequoia.",
                       [{"company": "Acme", "round": "Series B", "amount": "$40M", "date": "2026-06"}], TODAY)
    assert (f.source, f.evidence) == ("profile", "Series B $40M, Jun 2026")


# ---- scoring -----------------------------------------------------------------------

@pytest.fixture
def profile():
    return load_profile(EXAMPLE)


def test_funding_moves_only_the_company_component(profile):
    plain = scoring.score(job(), profile, NOW)
    backed = scoring.score(job(description=job().description + " Backed by Accel."), profile, NOW)
    raised = scoring.score(job(description=job().description + " We raised a $20M Series A."), profile, NOW)
    assert plain.funding is None
    assert (plain.score_breakdown["company"], backed.score_breakdown["company"],
            raised.score_breakdown["company"]) == (6.0, 8.0, 10.0)
    for j in (backed, raised):  # nothing else changed
        assert {k: v for k, v in j.score_breakdown.items() if k != "company"} == \
            {k: v for k, v in plain.score_breakdown.items() if k != "company"}
    assert raised.score - plain.score == pytest.approx(4.0)


def test_funding_does_not_lift_a_blocked_location(profile):
    j = scoring.score(job(location="United States", description="We raised a $20M Series A."), profile, NOW)
    assert j.score <= 50


def test_boost_companies_still_wins(profile):
    profile["preferences"]["boost_companies"] = ["Acme"]
    assert scoring.score(job(), profile, NOW).score_breakdown["company"] == 10.0


def test_digest_lists_each_funded_company_once(tmp_path):
    pitch = " We've raised $25M in Series A funding."
    jobs = [job(url="https://x/1", description=job().description + pitch),
            job(url="https://x/2", title="SDET II", description=job().description + pitch),
            job(url="https://x/3", company="Plain Co")]
    digest = run(EXAMPLE, tmp_path, jobs=jobs, tailor_at=101).read_text(encoding="utf-8")
    section = digest.split("## Funding signals")[1]
    assert section.count("**Acme** (raised, from posting): We've raised $25M in Series A funding.") == 1
    assert "Plain Co" not in section


def test_digest_has_no_funding_section_without_signals(tmp_path):
    digest = run(EXAMPLE, tmp_path, jobs=[job()], tailor_at=101).read_text(encoding="utf-8")
    assert "Funding signals" not in digest
