"""Unit tests: parsers (recorded real payloads), scoring, LLM failover, fact guard, pipeline."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from jobagent import scoring, sources
from jobagent.llm import LLMChain
from jobagent.models import Job
from jobagent.pipeline import Tracker, load_profile, run
from jobagent.render import render_docx
from jobagent.tailor import Plan, deterministic_plan, guard, tailor

FIX = Path(__file__).parent / "fixtures"
EXAMPLE = Path(__file__).parent.parent / "profile.example.yaml"
NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)


@pytest.fixture
def profile():
    return load_profile(EXAMPLE)


def job(**kw) -> Job:
    base = dict(source="test", title="Senior SDET", company="Acme", url="https://x/1",
                description="Python, Pytest and Playwright. REST API testing. 5+ years.",
                location="Remote (worldwide)", remote=True, posted_at=NOW - timedelta(days=1))
    return Job(**{**base, **kw})


# ---- parsers ---------------------------------------------------------------------------

@pytest.mark.parametrize("name,parser", [("remoteok", sources.parse_remoteok),
                                         ("remotive", sources.parse_remotive),
                                         ("himalayas", sources.parse_himalayas)])
def test_parsers_handle_recorded_payloads(name, parser):
    jobs = parser(json.loads((FIX / f"{name}.json").read_text(encoding="utf-8")))
    assert jobs, f"{name}: no jobs parsed"
    for j in jobs:
        assert j.title and j.url.startswith("http") and j.remote
        assert "<" not in j.description  # HTML stripped


def test_remoteok_skips_legal_notice():
    assert sources.parse_remoteok([{"legal": "terms"}]) == []


def test_discover_survives_a_broken_source(monkeypatch):
    def boom(_):
        raise RuntimeError("API down")
    monkeypatch.setattr(sources, "SOURCES", {"bad": boom, "good": lambda q: [job(), job()]})
    assert len(sources.discover(["sdet"], boards={})) == 1  # deduped, and "bad" didn't stop the run


# ---- scoring ---------------------------------------------------------------------------

@pytest.mark.parametrize("title,ok", [
    ("Senior QA Automation Engineer", True), ("SDET Level 3", True), ("AI Agent Evaluator", True),
    ("Quality Engineer", True),                       # generic title, but description is Python/Pytest
    ("Freelance Writer", False), ("Supplier Quality Engineer - Remote", False),
    ("Quality Engineer, Footwear & Equipment", False), ("Customer Quality Engineer", False),
    ("Automation QA Teaching Experts (Python)", False),
])
def test_relevance_gate(title, ok):
    assert scoring.is_relevant(job(title=title)) is ok


def test_quality_title_without_software_signal_is_rejected():
    assert not scoring.is_relevant(job(title="Quality Engineer", description="Inspect castings and welds."))


@pytest.mark.parametrize("loc,blocked", [("United States", True), ("Canada", True), ("India", False),
                                         ("Argentina, Brazil, India, Japan", False), ("Worldwide", False),
                                         ("", False), ("APAC", False)])
def test_remote_roles_closed_to_india_are_capped(profile, loc, blocked):
    j = scoring.score(job(location=loc), profile, NOW)
    assert (j.score <= 50) is blocked


def test_good_fit_scores_above_tailor_threshold(profile):
    assert scoring.score(job(), profile, NOW).score >= 70


def test_weights_sum_to_100():
    assert sum(scoring.WEIGHTS.values()) == 100


@pytest.mark.parametrize("worse", [
    dict(description="Cypress, JavaScript, TypeScript, Appium, iOS, Android. 5 years."),  # skill gap
    dict(location="US only"),                                                               # can't work from India
    dict(title="Principal SDET"),                                                           # over-levelled
    dict(posted_at=NOW - timedelta(days=60)),                                               # stale
])
def test_each_weakness_lowers_the_score(profile, worse):
    assert scoring.score(job(**worse), profile, NOW).score < scoring.score(job(), profile, NOW).score


def test_breakdown_explains_total(profile):
    j = scoring.score(job(), profile, NOW)
    assert j.score == pytest.approx(sum(j.score_breakdown.values()), abs=0.2)
    assert "python" in j.matched_skills


@pytest.mark.parametrize("text", [
    "Improve test coverage and leverage storage", "High impact work", "Cover user scenarios",
    "Evaluate vendors", "Visit company.net", "Javanese speaker",
])
def test_everyday_words_are_not_skills(text):
    assert scoring.detect_skills(text) == set()


@pytest.mark.parametrize("text,skill", [
    ("LLM apps", "llm evaluation"), ("a RAG pipeline", "llm evaluation"), ("GenAI", "llm evaluation"),
    ("write evals", "llm evaluation"), ("AI evaluation", "llm evaluation"), ("evaluating models", "llm evaluation"),
    ("Pact tests", "contract testing"), ("iOS apps", "mobile testing"), ("Java 21", "java"),
    ("C# and SQL", "c#"), (".NET 8", "c#"), ("ASP.NET Core", "c#"), ("TLS", "networking"),
])
def test_real_skill_mentions_are_detected(text, skill):
    assert skill in scoring.detect_skills(text)


# ---- LLM failover ----------------------------------------------------------------------

class Fake:
    def __init__(self, name, ok=True, configured=True):
        self.name, self.ok, self.configured, self.calls = name, ok, configured, 0

    def available(self):
        return self.configured

    def complete(self, system, prompt, max_tokens):
        self.calls += 1
        if not self.ok:
            raise RuntimeError("500")
        return f"from {self.name}"


def test_chain_fails_over_and_skips_unconfigured():
    a, b, c = Fake("gemini", ok=False), Fake("unset", configured=False), Fake("claude")
    res = LLMChain([a, b, c]).complete("s", "p")
    assert res.provider == "claude" and a.calls == 1 and b.calls == 0


def test_chain_returns_none_when_all_fail():
    assert LLMChain([Fake("a", ok=False)]).complete("s", "p") is None


# ---- fact guard ------------------------------------------------------------------------

def test_guard_reverts_invented_numbers_and_skills(profile):
    plan = Plan(summary="Senior SDET with 12 years of Cypress.", skills_order=["Performance", "Nope"],
                bullets=[{"id": "framework", "text": "Built a framework that cut regression by 95%."},
                         {"id": "api", "text": "Automated REST API tests for 20+ microservices using Cypress."},
                         {"id": "perf", "text": "Load-tested critical APIs, cutting p95 latency by 21%."},
                         {"id": "ghost", "text": "Led a team of 40."}],
                projects=["qualitygate", "made-up"])
    out = guard(plan, profile, repo_ok=lambda url: True)
    texts = {b["id"]: b["text"] for b in out.bullets}
    originals = {b["id"]: b["text"] for b in profile["experience"][0]["bullets"]}
    assert texts["framework"] == originals["framework"]        # 95% invented -> reverted
    assert texts["api"] == originals["api"]                    # Cypress invented -> reverted
    assert texts["perf"].startswith("Load-tested")             # honest rewording kept
    assert "ghost" not in texts
    assert out.summary == profile["summary"]
    assert out.skills_order[0] == "Performance" and "Nope" not in out.skills_order
    assert out.projects == ["qualitygate"]
    assert len(out.violations) >= 4


def test_guard_drops_projects_whose_repo_404s(profile):
    plan = deterministic_plan(profile, job(), repo_ok=lambda url: False)
    assert plan.projects == []


def test_tailor_without_llm_is_deterministic_and_relevant(profile):
    plan = tailor(profile, job(description="JMeter load testing and performance"), None, lambda u: True)
    assert plan.provider == "deterministic"
    assert plan.bullets[0]["id"] == "perf"   # most relevant bullet first


def test_tailor_uses_llm_output_when_valid(profile):
    class JsonFake(Fake):
        def complete(self, system, prompt, max_tokens):
            return json.dumps({"summary": profile["summary"], "skills_order": ["Performance"],
                               "bullets": [{"id": "perf", "text": "Cut p95 latency by 21% via JMeter load tests."}],
                               "projects": []})
    plan = tailor(profile, job(), LLMChain([JsonFake("gemini")]), lambda u: True)
    assert plan.provider == "gemini" and plan.violations == []


def test_render_docx(profile, tmp_path):
    path = render_docx(profile, deterministic_plan(profile, job(), lambda u: True), tmp_path / "r.docx")
    from docx import Document
    text = "\n".join(p.text for p in Document(path).paragraphs)
    assert profile["name"] in text and "Experience" in text


# ---- pipeline --------------------------------------------------------------------------

def test_pipeline_writes_digest_tracker_and_skips_seen_jobs(tmp_path):
    jobs = [job(), job(title="Freelance Writer", company="Other"), job(company="Beta", location="US only")]
    digest = run(EXAMPLE, tmp_path, jobs=jobs, chain=None, repo_ok=lambda u: True)
    body = digest.read_text(encoding="utf-8")
    assert "Acme" in body and "Freelance Writer" not in body
    assert list(digest.parent.glob("*/resume.docx"))
    tracker = Tracker(tmp_path / "tracker.csv")
    assert {r["company"] for r in tracker.rows} == {"Acme", "Beta"}
    run(EXAMPLE, tmp_path, jobs=jobs, chain=None, repo_ok=lambda u: True)  # second day: nothing new
    assert len(Tracker(tmp_path / "tracker.csv").rows) == 2
