# Job Agent

![CI](https://github.com/hemanth361/job-agent/actions/workflows/ci.yml/badge.svg)

**Finds fresh SDET / QA automation / AI-evaluation roles, scores them against my profile, and writes a tailored resume for every good match. A human applies.**

I built this for my own job search. The design choices are the ones I'd want in any production agent: deterministic where it can be, an LLM only where it adds value, a guard rail between the model and anything it writes, and no automated actions on third-party accounts.

```mermaid
flowchart LR
    S[Public job APIs<br/>RemoteOK · Remotive · Himalayas] --> D[discover<br/>dedupe across boards]
    D --> F[relevance gate<br/>software QA only]
    F --> SC[score 0-100<br/>explainable weights]
    SC -->|≥ 70| T[tailor<br/>Gemini → Claude → deterministic]
    T --> G[fact guard<br/>revert invented facts]
    G --> R[resume.docx]
    SC --> DG[digest.md + tracker.csv]
    R --> DG
    DG --> H((human applies))
```

## How it works

| Stage | What it does | Why it's built this way |
|---|---|---|
| Discover | Pulls from official public job APIs; one failing source never stops the run | No logged-in scraping, no ToS risk; each job keeps its source link for attribution |
| Relevance gate | Keeps software QA/SDET/eval roles; drops "Supplier Quality Engineer"-type manufacturing roles | First live run showed `quality` alone matched footwear and metallurgy jobs |
| Score | skills 40 · experience 20 · salary 15 · company 10 · location 10 · recency 5 | Deterministic and free, so it runs on every job daily; every point is explainable in the digest |
| Location cap | Remote roles restricted to countries I can't work from are capped at 50 | "Remote (US only)" needs work authorisation; tailoring for it wastes time |
| Tailor | LLM reorders and rewords bullets, skills and summary to mirror the posting | Cheap model first (Gemini), Claude as fallback, deterministic keyword ranking if both are down |
| Fact guard | Reverts any change that adds a number, a skill or a project not in the base profile; drops projects whose GitHub repo 404s | An LLM editing a resume will eventually invent a metric. The guard makes that impossible to ship |
| Output | ATS-friendly single-column DOCX per job, a ranked digest, and a CSV tracker that de-dupes across days | Human-in-the-loop first; auto-apply is deliberately not implemented |

## Results from the first live run (2026-12-08)

| Metric | Value |
|---|---|
| Jobs fetched (3 boards) | 210 |
| Relevant and new after the gate | 81 |
| Scored ≥ 70 (resume tailored) | 13 |
| Scored ≥ 80 (priority) | 5 |
| Unit tests | 37 passing, no network needed |

## Run it

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev,claude]"
cp profile.example.yaml profile.yaml               # your facts; git-ignored
python -m jobagent run --profile profile.yaml --out out --no-llm   # deterministic, no keys needed
```

LLM tailoring (optional): set `GEMINI_API_KEY` and/or `ANTHROPIC_API_KEY`. The chain order comes from `JOBAGENT_LLM_CHAIN` (default `gemini,claude`); models come from `JOBAGENT_GEMINI_MODEL` and `JOBAGENT_CLAUDE_MODEL`.

```bash
pytest -q && ruff check .
```

## Roadmap

- [x] Discover → score → tailor → digest, with an LLM failover chain and a fact guard
- [ ] Cover notes and recruiter emails drafted per job (same fact guard)
- [ ] More sources: Wellfound, Instahyre and company career pages (Greenhouse / Lever / Ashby public job APIs)
- [ ] Funding-signal boost: rank recently funded startups higher
- [ ] Postgres + scheduled worker + web dashboard + Telegram daily digest
- [ ] Optional auto-apply behind a flag, only on low-risk portals, never LinkedIn

## Known limitations

- Scoring is keyword-based: it can't tell "Python required" from "Python nice to have".
- Salary is only scored when a board publishes it (most don't).
- PDF export isn't built yet; DOCX is accepted by every ATS I've checked.
