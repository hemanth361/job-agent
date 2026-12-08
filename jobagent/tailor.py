"""Per-job resume tailoring with a fact guard.

The LLM may reorder and reword, never invent. `guard()` checks every proposed change
against the base profile and reverts anything that adds a number, a skill or a project
the base resume does not have. Without any LLM, `deterministic_plan()` still tailors
by ranking bullets and skills on keyword overlap with the job.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from jobagent.llm import LLMChain
from jobagent.models import Job
from jobagent.scoring import detect_skills

NUM = re.compile(r"\d+(?:[.,]\d+)?")


@dataclass
class Plan:
    summary: str
    skills_order: list[str]
    bullets: list[dict]  # [{"id", "text"}] in display order
    projects: list[str]
    provider: str = "deterministic"
    violations: list[str] = field(default_factory=list)


def _bullets(profile: dict) -> dict[str, str]:
    return {b["id"]: b["text"] for e in profile["experience"] for b in e["bullets"]}


def _overlap(text: str, job_terms: set[str]) -> int:
    return len(detect_skills(text) & job_terms)


def deterministic_plan(profile: dict, job: Job, repo_ok: Callable[[str], bool]) -> Plan:
    terms = detect_skills(f"{job.title} {job.description}")
    bullets = sorted(_bullets(profile).items(), key=lambda kv: -_overlap(kv[1], terms))
    cats = sorted(profile["skills"], key=lambda c: -_overlap(" ".join(profile["skills"][c]), terms))
    projects = [p["id"] for p in sorted(profile.get("projects", []),
                                        key=lambda p: -_overlap(p["text"] + " " + p["stack"], terms))
                if repo_ok(p.get("repo", ""))]
    return Plan(profile["summary"], cats, [{"id": i, "text": t} for i, t in bullets], projects)


SYSTEM = (
    "You tailor a resume to one job posting. Hard rules:\n"
    "- Use ONLY facts present in the base resume JSON. Never add skills, tools, employers, titles, "
    "dates, metrics or certifications.\n"
    "- You may reorder bullets, drop weak ones, and reword them to mirror the posting's language, "
    "keeping every number exactly as written.\n"
    '- Return JSON only: {"summary": str, "skills_order": [category names], '
    '"bullets": [{"id": str, "text": str}], "projects": [project ids]}'
)


def llm_plan(profile: dict, job: Job, chain: LLMChain) -> Plan | None:
    base = {k: profile[k] for k in ("summary", "skills", "experience", "projects") if k in profile}
    prompt = (f"BASE RESUME JSON:\n{json.dumps(base)}\n\nJOB: {job.title} at {job.company}\n"
              f"{job.description[:6000]}\n\nReturn the tailored JSON.")
    res = chain.complete(SYSTEM, prompt, max_tokens=8000)
    if not res:
        return None
    raw = res.text.strip()
    raw = raw[raw.find("{"): raw.rfind("}") + 1]
    try:
        data = json.loads(raw)
        return Plan(data["summary"], list(data["skills_order"]), list(data["bullets"]),
                    list(data.get("projects", [])), provider=res.provider)
    except (ValueError, KeyError, TypeError):
        return None


def guard(plan: Plan, profile: dict, repo_ok: Callable[[str], bool]) -> Plan:
    """Revert any change that introduces facts not in the base resume."""
    originals = _bullets(profile)
    have = detect_skills(json.dumps(profile))
    all_nums = set(NUM.findall(json.dumps(profile)))
    v = plan.violations

    def new_facts(text: str, source: str, nums: set[str]) -> list[str]:
        bad = [f"number {n}" for n in NUM.findall(text) if n not in nums]
        bad += [f"skill {s}" for s in detect_skills(text) - have]
        return bad

    clean = []
    for b in plan.bullets:
        bid, text = b.get("id"), str(b.get("text", ""))
        if bid not in originals:
            v.append(f"dropped unknown bullet id {bid!r}")
            continue
        bad = new_facts(text, originals[bid], set(NUM.findall(originals[bid])))
        if bad:
            v.append(f"bullet {bid}: reverted ({', '.join(bad)})")
            text = originals[bid]
        clean.append({"id": bid, "text": text})
    plan.bullets = clean or [{"id": i, "text": t} for i, t in originals.items()]

    bad = new_facts(plan.summary, profile["summary"], all_nums)
    if bad:
        v.append(f"summary: reverted ({', '.join(bad)})")
        plan.summary = profile["summary"]

    cats = [c for c in plan.skills_order if c in profile["skills"]]
    plan.skills_order = cats + [c for c in profile["skills"] if c not in cats]

    known = {p["id"]: p for p in profile.get("projects", [])}
    kept = []
    for pid in plan.projects:
        if pid not in known:
            v.append(f"dropped unknown project {pid!r}")
        elif not repo_ok(known[pid].get("repo", "")):
            v.append(f"dropped project {pid!r}: repo not reachable")
        else:
            kept.append(pid)
    plan.projects = kept
    return plan


def tailor(profile: dict, job: Job, chain: LLMChain | None, repo_ok: Callable[[str], bool]) -> Plan:
    plan = llm_plan(profile, job, chain) if chain else None
    return guard(plan or deterministic_plan(profile, job, repo_ok), profile, repo_ok)


# ---- rendering ---------------------------------------------------------------------------

def render_docx(profile: dict, plan: Plan, path: Path) -> Path:
    """Single-column, ATS-friendly DOCX: standard headings, no tables or images."""
    from docx import Document
    from docx.shared import Pt

    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(10.5)
    c = profile["contact"]
    doc.add_heading(profile["name"], level=0)
    doc.add_paragraph(profile["headline"])
    doc.add_paragraph(" · ".join(x for x in (c.get("location"), c.get("phone"), c.get("email"),
                                             c.get("linkedin"), c.get("github")) if x))
    doc.add_heading("Summary", level=1)
    doc.add_paragraph(plan.summary)
    doc.add_heading("Skills", level=1)
    for cat in plan.skills_order:
        p = doc.add_paragraph(style="List Bullet")
        p.add_run(f"{cat}: ").bold = True
        p.add_run(", ".join(profile["skills"][cat]))
    doc.add_heading("Experience", level=1)
    shown = {b["id"] for b in plan.bullets}
    for e in profile["experience"]:
        p = doc.add_paragraph()
        p.add_run(f"{e['company']}, {e['location']}").bold = True
        p.add_run(f"  {e['dates']}")
        for role in e.get("roles", []):
            doc.add_paragraph(role)
        for b in plan.bullets:
            if b["id"] in {x["id"] for x in e["bullets"]} and b["id"] in shown:
                doc.add_paragraph(b["text"], style="List Bullet")
    if plan.projects:
        doc.add_heading("Projects", level=1)
        known = {p["id"]: p for p in profile.get("projects", [])}
        for pid in plan.projects:
            pr = known[pid]
            p = doc.add_paragraph(style="List Bullet")
            p.add_run(f"{pr['name']} ({pr['stack']}). ").bold = True
            p.add_run(f"{pr['text']} {pr['repo']}")
    for section in ("education", "certifications", "achievements"):
        if profile.get(section):
            doc.add_heading(section.capitalize(), level=1)
            for line in profile[section]:
                doc.add_paragraph(line, style="List Bullet")
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    return path
