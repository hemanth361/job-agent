"""discover -> filter -> score -> tailor resume + draft outreach -> digest. The human applies.

Auto-apply is deliberately absent: the brief's decision is human-in-the-loop first,
and LinkedIn auto-apply is never allowed.
"""
from __future__ import annotations

import csv
import json
import logging
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path

import requests
import yaml

from jobagent import outreach, render, scoring, sources, tailor
from jobagent.llm import LLMChain
from jobagent.models import Job, posting_url

log = logging.getLogger(__name__)
TRACKER_FIELDS = ["date", "key", "company", "role", "url", "source", "score", "remote", "status", "notes"]


def load_profile(path: Path) -> dict:
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    prefs = profile.setdefault("preferences", {})
    # Skills the scorer credits him with = vocabulary terms found anywhere in his resume.
    prefs.setdefault("skill_keys", sorted(scoring.detect_skills(yaml.safe_dump(profile))))
    return profile


@lru_cache(maxsize=64)
def repo_exists(url: str) -> bool:
    """Only list GitHub repos a recruiter can actually open."""
    if not url:
        return False
    try:
        return requests.head(url if url.startswith("http") else f"https://{url}",
                             allow_redirects=True, timeout=10).status_code == 200
    except requests.RequestException:
        return False


def short_location(job: Job) -> str:
    """Shorten the long country lists of remote roles; an on-site address is shown as published."""
    loc = job.location
    parts = [p.strip() for p in loc.split(",") if p.strip()]
    if not job.remote or len(parts) <= 3:
        return loc
    india = " incl. India" if any(p.lower() == "india" for p in parts) else ""
    return f"Remote, {len(parts)} countries{india}"


class Tracker:
    def __init__(self, path: Path):
        self.path = path
        self.rows: list[dict] = []
        if path.exists():
            with path.open(newline="", encoding="utf-8") as f:
                self.rows = list(csv.DictReader(f))

    def seen(self, job: Job) -> bool:
        """Same company + title, or the same posting URL (a role retitled on the same page is not new)."""
        url_key = posting_url(job.url)
        return any(r["key"] == job.key or (url_key and posting_url(r["url"]) == url_key) for r in self.rows)

    def add(self, job: Job, status: str, notes: str = "") -> None:
        self.rows.append({"date": date.today().isoformat(), "key": job.key, "company": job.company,
                          "role": job.title, "url": job.url, "source": job.source, "score": job.score,
                          "remote": "yes" if job.remote else "no", "status": status, "notes": notes})

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=TRACKER_FIELDS)
            w.writeheader()
            w.writerows(self.rows)

    def record_run(self, *args, **kwargs) -> None:
        """Run history needs the database store; the CSV only keeps jobs."""


def run(profile_path: Path, out_dir: Path, jobs: list[Job] | None = None, chain: LLMChain | None = None,
        tailor_at: float = 70, priority_at: float = 80, repo_ok=repo_exists, limit: int = 30,
        tracker: Tracker | None = None) -> Path:
    """`tracker` defaults to out_dir/tracker.csv; pass a store.Store to keep state in SQLite or Postgres."""
    started = datetime.now(timezone.utc)
    profile = load_profile(profile_path)
    prefs = profile["preferences"]
    tracker = tracker if tracker is not None else Tracker(out_dir / "tracker.csv")
    if jobs is None:
        jobs = sources.discover(prefs.get("queries", ["qa automation", "sdet"]), boards=prefs.get("boards"))

    fresh = [j for j in jobs if scoring.is_relevant(j) and not tracker.seen(j)]
    ranked = sorted((scoring.score(j, profile) for j in fresh), key=lambda j: -j.score)[:limit]

    today = out_dir / date.today().isoformat()
    n_tailor = sum(j.score >= tailor_at for j in ranked)
    n_priority = sum(j.score >= priority_at for j in ranked)
    lines = [f"# Job digest {date.today().isoformat()}", "",
             f"Found {len(jobs)} · relevant & new {len(fresh)} · ≥{tailor_at:g}: {n_tailor} · "
             f"≥{priority_at:g}: {n_priority}",
             "", "| # | Score | Role | Company | Location | Source | Resume | Drafts |",
             "|---|---|---|---|---|---|---|---|"]
    notes, gaps, pdf_notes = [], [], []
    for i, job in enumerate(ranked, 1):
        resume = links = ""
        if job.score >= tailor_at:
            plan = tailor.tailor(profile, job, chain, repo_ok)
            path = render.render_docx(profile, plan, today / job.slug / "resume.docx")
            resume = f"[docx]({path.relative_to(out_dir).as_posix()})"
            pdf = path.with_suffix(".pdf")
            try:
                pages = render.render_pdf(profile, plan, pdf)
            except render.UnsupportedText as e:  # the DOCX is still good; say so instead of losing the job
                pdf_notes.append(f"- **{job.company}**, {job.title}: no PDF, use the DOCX ({e})")
            else:
                resume = f"[pdf]({pdf.relative_to(out_dir).as_posix()}) · {resume}"
                if pages > render.MAX_PAGES:
                    pdf_notes.append(f"- **{job.company}**, {job.title}: PDF runs to {pages} pages")
            drafts = outreach.draft(profile, job, chain, repo_ok)
            paths = outreach.render(profile, job, drafts, today / job.slug)
            links = " · ".join(f"[{label}]({paths[kind].relative_to(out_dir).as_posix()})"
                               for kind, label in (("cover_note", "note"), ("email", "email")))
            violations = plan.violations + [v for d in drafts.values() for v in d.violations]
            if violations:
                notes.append(f"- **{job.company}**: fact guard reverted {len(violations)} change(s): "
                             + "; ".join(violations[:5]))
            missing = outreach.skill_gaps(profile, job)
            if missing:
                gaps.append(f"- **{job.company}**, {job.title}: {', '.join(missing)}")
            tracker.add(job, "tailored", f"by {plan.provider}")
        else:
            tracker.add(job, "scored")
        title = job.title.replace("|", r"\|")  # an unescaped pipe would split the table row
        star = " ⭐" if job.score >= priority_at else ""
        lines.append(f"| {i} | {job.score:g}{star} | [{title}]({job.url}) | {job.company} | "
                     f"{short_location(job)} | {job.source} | {resume} | {links} |")
    funded = {}  # one line per company, from its best-ranked job
    for j in ranked:
        if j.funding:
            funded.setdefault(j.company, f"- **{j.company}** ({j.funding.kind}, from {j.funding.source}): "
                                         f"{j.funding.evidence}")
    if funded:
        lines += ["", "## Funding signals",
                  "Scored a little higher (company component). Check the claim before you mention it.",
                  *funded.values()]
    if notes:
        lines += ["", "## Fact guard", *notes]
    if pdf_notes:
        lines += ["", "## PDF", *pdf_notes]
    if gaps:
        lines += ["", "## Asked for, not in your profile", "Left out of the drafts. Prepare an honest answer.", *gaps]
    lines += ["", "Apply yourself from each link; drafts are never sent for you. "
              f"Sources: {', '.join(sorted({j.source for j in jobs})) or 'none'}."]
    tracker.record_run(started, fetched=len(jobs), relevant=len(fresh), tailored=n_tailor,
                       sources=sorted({j.source for j in jobs}))
    tracker.save()
    today.mkdir(parents=True, exist_ok=True)
    digest = today / "digest.md"
    digest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # The same run as data, for notifiers (Telegram) that must not parse the Markdown.
    summary = {"date": date.today().isoformat(), "found": len(jobs), "relevant": len(fresh),
               "tailor_at": tailor_at, "priority_at": priority_at, "n_tailor": n_tailor, "n_priority": n_priority,
               "jobs": [{"score": j.score, "title": j.title, "company": j.company, "location": short_location(j),
                         "url": j.url, "source": j.source} for j in ranked],
               "funded": len(funded), "fact_guard": len(notes), "skill_gaps": len(gaps)}
    (today / "digest.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return digest
