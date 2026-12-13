"""Company boards (Greenhouse / Lever / Ashby): parsers on recorded payloads, location rules, gate."""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from jobagent import scoring, sources
from jobagent.models import Job
from jobagent.pipeline import run

FIX = Path(__file__).parent / "fixtures"
EXAMPLE = Path(__file__).parent.parent / "profile.example.yaml"


def payload(name):
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


def job(**kw) -> Job:
    return Job(**{**dict(source="t", title="Senior SDET", company="Acme", url="https://x/1",
                         description="Python and Pytest.", location="Bengaluru, India"), **kw})


# ---- parsers ---------------------------------------------------------------------------

def test_greenhouse_unescapes_twice_and_uses_the_configured_company_name():
    j = sources.parse_greenhouse(payload("greenhouse"), "Rubrik")[0]
    assert (j.title, j.company, j.location) == ("Software Engineer - UI Test", "Rubrik", "Bangalore, India")
    assert "<" not in j.description and "&" not in j.description and "UI automation" in j.description
    assert not j.remote and j.posted_at.date().isoformat() == "2026-11-12"


def test_lever_reads_requirements_from_lists_and_epoch_milliseconds():
    lead, sdet = sources.parse_lever(payload("lever"), "X")
    assert {"jmeter", "k6", "python"} <= scoring.detect_skills(lead.description)
    assert "jmeter" not in payload("lever")[0]["description"].lower()  # i.e. it came from `lists`
    assert lead.posted_at.year == 2026 and lead.remote
    assert sdet.location == "Gurugram"


def test_lever_adds_india_when_only_the_country_code_says_so():
    item = {**payload("lever")[0], "country": "IN", "categories": {"location": "Head Office"}}
    assert sources.parse_lever([item], "X")[0].location == "Head Office, India"


@pytest.mark.parametrize("interval,expected", [
    ("per-year-salary", (10, 20, "USD")), ("per-hour-wage", (None, None, "")),
])
def test_lever_ignores_pay_that_is_not_annual(interval, expected):
    item = {**payload("lever")[0], "salaryRange": {"min": 10, "max": 20, "currency": "USD", "interval": interval}}
    j = sources.parse_lever([item], "X")[0]
    assert (j.salary_min, j.salary_max, j.currency) == expected


def test_ashby_reads_salary_all_locations_and_remote_flag():
    us, india = sources.parse_ashby(payload("ashby"), "X")
    assert (us.salary_min, us.salary_max, us.currency) == (160000, 195000, "USD")
    assert us.location == "San Francisco, CA; Boston, MA; New York, NY" and not us.remote
    assert india.remote and india.location == "India" and india.salary_min is None


def test_ashby_skips_unlisted_roles():
    data = payload("ashby")
    data["jobs"][0]["isListed"] = False
    assert len(sources.parse_ashby(data, "X")) == 1


# ---- fetching --------------------------------------------------------------------------

def test_one_dead_board_does_not_lose_the_others(monkeypatch, caplog):
    def fake_get(url, **params):
        if "gone" in url:
            raise RuntimeError("404")
        return payload("ashby")
    monkeypatch.setattr(sources, "_get", fake_get)
    assert len(sources.fetch_boards({"ashby": {"gone": "Gone", "ok": "Ok"}})) == 2
    assert "ashby/gone" in caplog.text


def test_unknown_ats_in_profile_is_an_error_not_an_empty_result():
    with pytest.raises(ValueError, match="greenhose"):
        sources.fetch_boards({"greenhose": {"gitlab": "GitLab"}})


def test_default_boards_only_name_supported_systems():
    assert set(sources.DEFAULT_BOARDS) == set(sources.ATS)


def test_dedupe_keeps_the_city_he_can_work_in(monkeypatch):
    toronto, india = job(location="Toronto, Canada"), job(location="Bengaluru, India")
    monkeypatch.setattr(sources, "SOURCES", {"a": lambda q: [toronto, india]})
    assert sources.discover([], boards={}) == [india]
    monkeypatch.setattr(sources, "SOURCES", {"a": lambda q: [india, toronto]})
    assert sources.discover([], boards={}) == [india]


def test_pipeline_passes_profile_boards_through(tmp_path, monkeypatch):
    seen = {}

    def fake(queries, boards=None):
        seen["boards"] = boards
        return [job(source="Lever")]
    monkeypatch.setattr(sources, "discover", fake)
    profile = tmp_path / "p.yaml"
    profile.write_text(EXAMPLE.read_text(encoding="utf-8") + "\n  boards: {lever: {acme: Acme}}\n", encoding="utf-8")
    digest = run(profile, tmp_path, repo_ok=lambda u: True)
    assert seen["boards"] == {"lever": {"acme": "Acme"}}
    assert "Sources: Lever." in digest.read_text(encoding="utf-8")


def test_digest_never_calls_an_on_site_role_remote_and_survives_pipes(tmp_path):
    cities = "Bengaluru, Karnataka, India; Gurugram, Haryana, India"
    digest = run(EXAMPLE, tmp_path, jobs=[job(title="SDET | Payments", location=cities)], repo_ok=lambda u: True)
    row = next(x for x in digest.read_text(encoding="utf-8").splitlines() if "SDET" in x)
    assert "Remote" not in row and cities in row
    assert row.replace(r"\|", "").count("|") == 9  # 8 columns


# ---- location rules --------------------------------------------------------------------

@pytest.mark.parametrize("loc,remote,blocked", [
    ("Bengaluru", True, False), ("Remote - India", True, False), ("Bangalore, IND", False, False),
    ("Remote", True, False), ("Remote, APAC", True, False),
    ("Toronto, Canada", False, True), ("Singapore, APAC", False, True),          # on-site abroad
    ("US Remote", True, True), ("San Francisco, Remote", True, True),            # ended in "remote" -> was open
    ("Indianapolis, Indiana", True, True), ("Kuala Lumpur, Malaysia", True, True),  # "india"/"asia" substrings
    ("Taguig, NCR, Philippines", False, True),
])
def test_location_blocked(loc, remote, blocked):
    assert scoring.location_blocked(job(location=loc, remote=remote)) is blocked


@pytest.mark.parametrize("text,offered", [
    ("We offer visa sponsorship.", True), ("We will sponsor your work visa.", True),
    ("Great team. Visa sponsorship is not available.", False), ("We can't sponsor visas.", False),
    ("Must work without visa sponsorship.", False), ("Relocation assistance provided.", False), ("", False),
])
def test_on_site_abroad_counts_only_if_a_visa_is_offered(text, offered):
    assert scoring.location_blocked(job(location="Berlin, Germany", description=text)) is not offered


# ---- relevance gate --------------------------------------------------------------------

@pytest.mark.parametrize("title,ok", [
    ("Senior Site Reliability Engineer", False), ("Senior Engineering Manager - Evaluation", False),
    ("Security and Automation Engineer", False), ("Senior Application Security Tester", False),
    ("Italian Audio Evaluations Specialist - Freelance AI Trainer Project", False),
    ("Thai - AI Product Evaluator", False), ("AI Linguistic Evaluator - Telugu", False),
    ("AI Evaluation Specialist - Rubrics - AI Trainer", False),
    ("SDET 3 - Model Evaluation", True), ("Data Scientist, Evaluations", True), ("Lead SDET - AI", True),
    ("AI Agent Evaluator", True), ("Test Automation Engineer", True), ("Software Engineer - UI Test", True),
])
def test_gate_on_titles_seen_live(title, ok):
    assert scoring.is_relevant(job(title=title)) is ok


def test_years_in_the_title_outrank_the_description():
    now = datetime(2026, 12, 13, tzinfo=timezone.utc)
    prefs = {"preferences": {"years_experience": 5}}
    text = "3+ years of Python."
    plain = scoring.score(job(description=text), prefs, now)
    senior = scoring.score(job(title="Senior SDET (15+ Years)", description=text), prefs, now)
    assert senior.score_breakdown["experience"] < plain.score_breakdown["experience"]
