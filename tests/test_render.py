"""The PDF is checked the way an applicant tracking system reads it: by extracting its text."""
import re
from pathlib import Path

import pytest
from docx import Document
from pypdf import PdfReader

from jobagent import render
from jobagent.models import Job
from jobagent.pipeline import load_profile, run
from jobagent.render import UnsupportedText, pdf_text, render_docx, render_pdf, resume_blocks
from jobagent.tailor import deterministic_plan

EXAMPLE = Path(__file__).parent.parent / "profile.example.yaml"
JOB = Job("test", "Senior SDET", "Acme", "https://x/1", "Python, Pytest and Playwright. REST API. 5+ years.",
          "Remote (worldwide)", True)


@pytest.fixture
def profile():
    return load_profile(EXAMPLE)


def plan_for(profile):
    return deterministic_plan(profile, JOB, lambda u: True)


def squash(text: str) -> str:
    """Compare content, not line breaks or bullets."""
    return re.sub(r"[\s•]+", "", text)


def extracted(path: Path) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(path).pages)


def links(path: Path) -> set[str]:
    return {a.get_object()["/A"]["/URI"] for page in PdfReader(path).pages for a in page.get("/Annots") or []}


def test_every_block_is_extractable_in_reading_order(profile, tmp_path):
    plan = plan_for(profile)
    render_pdf(profile, plan, tmp_path / "r.pdf")
    expected = "".join(b.lead + b.text for b in resume_blocks(profile, plan))
    assert squash(extracted(tmp_path / "r.pdf")) == squash(expected)


def test_no_control_characters_reach_the_parser(profile, tmp_path):
    """Built-in PDF fonts store a bullet as 0x7F, which extracts as garbage in front of every line."""
    render_pdf(profile, plan_for(profile), tmp_path / "r.pdf")
    text = extracted(tmp_path / "r.pdf")
    assert "•" in text and not re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ufffd]", text)


def test_pdf_and_docx_say_the_same_thing(profile, tmp_path):
    plan = plan_for(profile)
    render_pdf(profile, plan, tmp_path / "r.pdf")
    docx = render_docx(profile, plan, tmp_path / "r.docx")
    assert squash(extracted(tmp_path / "r.pdf")) == squash("".join(p.text for p in Document(docx).paragraphs))


def test_markup_characters_are_text_not_tags(profile, tmp_path):
    plan = plan_for(profile)
    plan.summary = "R&D for <b>C++</b> & p95 < 200 ms, AT&amp;T"
    render_pdf(profile, plan, tmp_path / "r.pdf")
    assert squash(plan.summary) in squash(extracted(tmp_path / "r.pdf"))


def test_contact_and_repo_links_are_clickable(profile, tmp_path):
    render_pdf(profile, plan_for(profile), tmp_path / "r.pdf")
    # The GitHub profile is a prefix of the repo address: each must keep its own target.
    assert links(tmp_path / "r.pdf") == {
        "mailto:alex@example.com", "https://linkedin.com/in/alex-example", "https://github.com/alex-example",
        "https://github.com/alex-example/qualitygate"}


def test_addresses_in_llm_text_are_not_linked(profile, tmp_path):
    plan = plan_for(profile)
    plan.summary = "See evil.example/phish"
    render_pdf(profile, plan, tmp_path / "r.pdf")
    assert not any("evil" in u for u in links(tmp_path / "r.pdf"))


@pytest.mark.parametrize("raw,shown", [
    ("3 days → 4 hours", "3 days -> 4 hours"),
    ("≥ 20 services", ">= 20 services"),
    ("end\u2011to\u2011end", "end-to-end"),
    ("zero\u200bwidth", "zerowidth"),
    ("Jose\u0301", "José"),
    ("2021 – Present · “p95” • 3×", "2021 – Present · “p95” · 3×"),
])
def test_text_is_mapped_to_drawable_characters(raw, shown):
    assert pdf_text(raw) == shown


def test_undrawable_text_is_an_error_and_writes_nothing(profile, tmp_path):
    plan = plan_for(profile)
    plan.summary = "हेमंत"
    with pytest.raises(UnsupportedText, match=r"U\+0939"):
        render_pdf(profile, plan, tmp_path / "r.pdf")
    assert not (tmp_path / "r.pdf").exists()


def with_bullets(profile, n):
    profile["experience"][0]["bullets"] = [
        {"id": f"b{i}", "text": f"Item {i}: automated REST API tests for a service and wired them into CI. " * 2}
        for i in range(n)]
    return profile


def body_size(path: Path) -> float:
    sizes = []
    PdfReader(path).pages[0].extract_text(
        visitor_text=lambda text, cm, tm, font, size: sizes.append(size) if "Item 0" in text else None)
    return sizes[0]


def test_font_shrinks_only_when_needed_and_stops_at_the_floor(profile, tmp_path):
    seen = {}
    for n in range(3, 90, 3):
        pages = render_pdf(with_bullets(profile, n), plan_for(profile), tmp_path / "r.pdf")
        assert pages == len(PdfReader(tmp_path / "r.pdf").pages)
        seen.setdefault(body_size(tmp_path / "r.pdf"), []).append(pages)
    assert set(seen) == set(render.FONT_SIZES)
    assert max(seen[10]) == max(seen[9.5]) == render.MAX_PAGES  # shrinking is what kept these at two pages
    assert max(seen[9]) > render.MAX_PAGES                      # too long is reported, not made unreadable


def test_output_is_reproducible(profile, tmp_path):
    for name in ("a", "b"):
        render_pdf(profile, plan_for(profile), tmp_path / name)
    assert (tmp_path / "a").read_bytes() == (tmp_path / "b").read_bytes()


# ---- pipeline --------------------------------------------------------------------------

def test_digest_links_both_formats(tmp_path):
    digest = run(EXAMPLE, tmp_path, jobs=[JOB], repo_ok=lambda u: True)
    targets = re.findall(r"\[(?:pdf|docx)\]\((.+?)\)", digest.read_text(encoding="utf-8"))
    assert [Path(t).name for t in targets] == ["resume.pdf", "resume.docx"]
    assert all((tmp_path / t).exists() for t in targets)
    assert "## PDF" not in digest.read_text(encoding="utf-8")


def test_pdf_failure_keeps_the_docx_and_is_reported(tmp_path):
    text = EXAMPLE.read_text(encoding="utf-8").replace("name: Alex Example", "name: हेमंत", 1)
    (tmp_path / "p.yaml").write_text(text, encoding="utf-8")
    body = run(tmp_path / "p.yaml", tmp_path, jobs=[JOB], repo_ok=lambda u: True).read_text(encoding="utf-8")
    assert "[docx](" in body and "[pdf](" not in body and "no PDF, use the DOCX" in body


def test_overlong_resume_is_flagged_in_the_digest(tmp_path, monkeypatch):
    monkeypatch.setattr(render, "MAX_PAGES", 0)
    body = run(EXAMPLE, tmp_path, jobs=[JOB], repo_ok=lambda u: True).read_text(encoding="utf-8")
    assert "PDF runs to 1 pages" in body
