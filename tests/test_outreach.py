"""Outreach drafts: the evidence guard, the fallback and what lands on disk."""
import json

import pytest
from test_agent import EXAMPLE, Fake, job

from jobagent import outreach
from jobagent.llm import LLMChain
from jobagent.pipeline import load_profile, run

OK = lambda url: True  # noqa: E731
FRAMEWORK, API, PERF = "bullet:framework", "bullet:api", "bullet:perf"


@pytest.fixture
def profile():
    return load_profile(EXAMPLE)


@pytest.fixture
def known(profile):
    return outreach.facts(profile, OK)


def problems(known, text, *evidence, kind="cover_note", **job_kw):
    return outreach.check([{"text": text, "evidence": list(evidence)}], kind, known, job(**job_kw))


class Scripted(Fake):
    def __init__(self, reply):
        super().__init__("gemini")
        self.reply, self.prompts = reply, []

    def complete(self, system, prompt, max_tokens):
        self.prompts.append(prompt)
        return self.reply if isinstance(self.reply, str) else json.dumps(self.reply)


# ---- guard: honest text passes ---------------------------------------------------------

@pytest.mark.parametrize("text,evidence", [
    ("I built a Python and Pytest framework that took regression from 3 days to 4 hours.", [FRAMEWORK]),
    ("My REST API tests cover 20+ microservices.", [API]),
    ("JMeter load tests I ran cut p95 latency by 21 percent.", [PERF]),
    ("I've spent five years on Python automation.", ["summary"]),
    ("The code is at https://github.com/alex-example/qualitygate.", ["project:qualitygate"]),
    ("I'm applying for the Senior SDET role at Acme.", []),
])
def test_backed_claims_pass(known, text, evidence):
    assert problems(known, text, *evidence) == []


def test_title_and_company_can_be_quoted_even_with_numbers_and_unknown_names(known):
    assert problems(known, "I'm applying for the SDET Level 3 (Kafka) role at 10up Labs.",
                    title="SDET Level 3 (Kafka)", company="10up Labs") == []


# ---- guard: each kind of embellishment is caught ----------------------------------------

@pytest.mark.parametrize("text,evidence,reason", [
    ("My framework cut regression by 95%.", [FRAMEWORK], "number 95 %"),
    ("My framework cut p95 latency by 21%.", [FRAMEWORK], "number 21 %"),           # real number, wrong fact
    ("The framework cut regression from 3 days to 4 minutes.", [FRAMEWORK], "number 4 minute"),  # unit swapped
    ("I have twelve years of automation behind me.", ["summary"], "number 12 year"),  # spelled out
    ("I have a decade in automation.", ["summary"], "number 10 year"),
    ("I automated tests for thousands of microservices.", [API], "number 1000"),
    ("I halved regression time.", [FRAMEWORK], "claim 'multiplier'"),
    ("I write Cypress tests daily.", ["summary"], "skill cypress"),
    ("I built the framework on Kubernetes.", [FRAMEWORK], "skill kubernetes"),        # real skill, wrong fact
    ("I use Python.", [], "skill python"),                                            # nothing cited
    ("My tests provision stacks with Terraform.", [FRAMEWORK], "name 'Terraform'"),   # not in the vocabulary
    ("I led the team that built the framework.", [FRAMEWORK], "claim 'led'"),
    ("I am an expert in test design.", ["summary"], "claim 'expert'"),
    ("Dear [Hiring Manager], hello.", [], "placeholder"),
    ("See https://evil.example/apply for details.", [], "link"),
    ("See evil.com for details.", [], "link"),
    ("Write to me at other@example.org please.", [], "link"),
    ("I build frameworks.", ["bullet:ghost"], "unknown evidence"),
])
def test_embellishments_are_caught(known, text, evidence, reason):
    found = problems(known, text, *evidence)
    assert any(reason in p for p in found), found


def test_overlong_draft_is_rejected(known):
    assert "over 150 words" in problems(known, "word " * 151, kind="email")


def test_in_progress_certificates_and_dead_repos_are_not_facts(profile):
    profile["certifications"] = ["ISTQB CTFL", "In progress: CKAD"]
    known = outreach.facts(profile, lambda url: False)
    assert "ISTQB CTFL" in known.values() and not any("CKAD" in v for v in known.values())
    assert not any(k.startswith("project:") for k in known)


# ---- drafts ----------------------------------------------------------------------------

@pytest.mark.parametrize("kw", [
    {}, dict(description="JMeter and k6 load testing"), dict(description="No known skills here"),
    dict(company=""), dict(description="Cypress, Appium, Kotlin"),
])
def test_deterministic_drafts_pass_the_same_guard(profile, known, kw):
    j = job(**kw)
    for kind, d in outreach.draft(profile, j, None, OK).items():
        assert outreach.check(d.paragraphs, kind, known, j) == []


def test_one_name_per_overlapping_skill(profile):
    opening = outreach.draft(profile, job(description="SQL"), None, OK)["email"].paragraphs[0]["text"]
    assert opening.endswith("The closest part of my stack is SQL.")


def test_skill_names_with_brackets_stay_whole(profile):
    profile["skills"]["Test automation"] = ["Playwright (Python, Java)", "Selenium WebDriver", "Pytest"]
    opening = outreach.draft(profile, job(), None, OK)["email"].paragraphs[0]["text"]
    assert "Python, Playwright, Pytest and REST API automation" in opening and "(" not in opening


def test_most_relevant_evidence_comes_first(profile):
    email = outreach.draft(profile, job(description="JMeter load testing"), None, OK)["email"]
    assert any(p["evidence"] == [PERF] for p in email.paragraphs)


def test_honest_llm_document_is_kept_and_embellished_one_falls_back(profile):
    good = [{"text": "I cut regression from 3 days to 4 hours with Python and Pytest.", "evidence": [FRAMEWORK]}]
    bad = [{"text": "I led a team of 12.", "evidence": [FRAMEWORK]}]
    out = outreach.draft(profile, job(), LLMChain([Scripted({"cover_note": good, "email": bad})]), OK)
    assert out["cover_note"].provider == "gemini" and out["cover_note"].paragraphs == good
    assert out["email"].provider == "deterministic" and "team of 12" not in str(out["email"].paragraphs)
    assert any("number 12" in v for v in out["email"].violations)


@pytest.mark.parametrize("reply", [
    "not json", "[]", {"cover_note": []}, {"cover_note": "text"}, {"cover_note": [{"text": "hi"}]},
    {"cover_note": [{"text": "hi", "evidence": [1]}]}, {"cover_note": [{"text": " ", "evidence": []}]},
])
def test_malformed_llm_output_falls_back(profile, reply):
    out = outreach.draft(profile, job(), LLMChain([Scripted(reply)]), OK)
    assert {d.provider for d in out.values()} == {"deterministic"}


def test_contact_details_never_reach_the_llm(profile):
    profile["contact"]["phone"] = "555-0100"
    llm = Scripted("{}")
    outreach.draft(profile, job(), LLMChain([llm]), OK)
    assert llm.prompts
    for private in ("alex@example.com", "555-0100", "Alex Example", "30 days"):
        assert private not in llm.prompts[0]


# ---- files and digest --------------------------------------------------------------------

def test_render_adds_greeting_logistics_and_signature(profile, tmp_path):
    j = job(title="Senior\nSDET")
    paths = outreach.render(profile, j, outreach.draft(profile, j, None, OK), tmp_path)
    email = paths["email"].read_text(encoding="utf-8")
    assert email.splitlines()[0] == "Subject: Senior SDET: application from Alex Example"
    for part in ("Hi Acme hiring team,", "notice period is 30 days", j.url, "alex@example.com"):
        assert part in email
    note = paths["cover_note"].read_text(encoding="utf-8")
    assert "Subject:" not in note and note.rstrip().endswith("github.com/alex-example")


def test_location_extras_become_their_own_sentence(profile, tmp_path):
    profile["contact"]["location"] = "Pune, India · Open to relocation"
    paths = outreach.render(profile, job(), outreach.draft(profile, job(), None, OK), tmp_path)
    assert "I'm based in Pune, India. Open to relocation." in paths["email"].read_text(encoding="utf-8")


def test_notice_period_is_omitted_when_not_set(profile, tmp_path):
    del profile["preferences"]["notice_period"]
    paths = outreach.render(profile, job(), outreach.draft(profile, job(), None, OK), tmp_path)
    assert "notice period" not in paths["email"].read_text(encoding="utf-8")


def test_digest_links_drafts_and_lists_gaps_only_for_tailored_jobs(tmp_path):
    jobs = [job(description="Python, Pytest, Playwright, REST API testing, Docker, Jenkins, SQL and Cypress. 5 years."),
            job(company="Beta", location="US only", description="Appium and Kotlin")]
    digest = run(EXAMPLE, tmp_path, jobs=jobs, chain=None, repo_ok=OK)
    body = digest.read_text(encoding="utf-8")
    assert "cover_note.txt" in body and "recruiter_email.txt" in body
    assert "- **Acme**, Senior SDET: cypress" in body and "kotlin" not in body
    assert len(list(digest.parent.glob("*/cover_note.txt"))) == len(list(digest.parent.glob("*/resume.docx"))) == 1
