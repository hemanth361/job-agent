# Job Agent

![CI](https://github.com/hemanth361/job-agent/actions/workflows/ci.yml/badge.svg)

**Finds fresh SDET / QA automation / AI-evaluation roles, scores them against my profile, and writes a tailored resume, cover note and recruiter email for every good match. A human applies.**

I built this for my own job search. The design choices are the ones I'd want in any production agent: deterministic where it can be, an LLM only where it adds value, a guard rail between the model and anything it writes, and no automated actions on third-party accounts.

```mermaid
flowchart LR
    S[Public job APIs<br/>RemoteOK · Remotive · Himalayas] --> D[discover<br/>dedupe across boards]
    D --> F[relevance gate<br/>software QA only]
    F --> SC[score 0-100<br/>explainable weights]
    SC -->|≥ 70| T[tailor<br/>Gemini → Claude → deterministic]
    T --> G[fact guard<br/>revert invented facts]
    G --> R[resume.docx]
    SC -->|≥ 70| O[outreach<br/>cover note + recruiter email]
    O --> EG[evidence guard<br/>each claim checked against its cited fact]
    EG --> N[cover_note.txt<br/>recruiter_email.txt]
    N --> DG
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
| Outreach | Drafts a cover note and a short recruiter email; greeting, links, notice period and signature are added by code | Contact details never reach the LLM, and nothing is ever sent |
| Evidence guard | Every paragraph cites the profile facts it uses, and is checked against *those* facts only; one failure and the whole document falls back to the deterministic draft | Prose embellishes more easily than a resume: "21%" is true of the load tests and false of the framework |
| Skill gaps | Digest lists what a posting asks for that the profile lacks | Tells me what to prepare, instead of letting a draft paper over it |
| Output | ATS-friendly single-column DOCX per job, a ranked digest, and a CSV tracker that de-dupes across days | Human-in-the-loop first; auto-apply is deliberately not implemented |

## Results from the first live run (2026-12-08)

| Metric | Value |
|---|---|
| Jobs fetched (3 boards) | 210 |
| Relevant and new after the gate | 81 |
| Scored ≥ 70 (resume tailored) | 13 |
| Scored ≥ 80 (priority) | 5 |

Second live run (2026-12-13), after adding drafts, deterministic mode:

| Metric | Value |
|---|---|
| Jobs fetched / relevant | 208 / 81 |
| Scored ≥ 70 (resume, note and email written) | 14 |
| Drafts passing the same evidence guard the LLM output faces | 28 of 28 |
| Job descriptions wrongly credited with "LLM evaluation" before the matcher fix | 34 of 81 |
| Scores that fix changed / jobs it moved across the 70 line | 8 / 2 |
| Unit tests | 104 passing, no network needed |

That matcher bug is worth a note: unanchored patterns let `rag` match "cove**rag**e" and `pact` match "im**pact**". I found it while building the guard, which uses the same matcher.

### What the evidence guard catches

| Draft says | Verdict |
|---|---|
| "cut regression by 95%" | number isn't in the cited fact |
| "my framework cut p95 latency by 21%" | real number, wrong fact |
| "from 3 days to 4 minutes" | unit swapped |
| "a decade in automation", "thousands of services", "halved" | numbers in words are still numbers |
| "I led the team", "expert in" | seniority the fact doesn't claim |
| "provisioned with Terraform" | name that appears nowhere in the profile |
| a link or address that isn't in the profile | blocked, so a posting can't inject one |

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
- [x] Cover notes and recruiter emails drafted per job (same fact guard)
- [ ] More sources: Wellfound, Instahyre and company career pages (Greenhouse / Lever / Ashby public job APIs)
- [ ] Funding-signal boost: rank recently funded startups higher
- [ ] Postgres + scheduled worker + web dashboard + Telegram daily digest
- [ ] Optional auto-apply behind a flag, only on low-risk portals, never LinkedIn

## Known limitations

- The evidence guard checks numbers, skills, names, links and seniority words. It can't judge tone or a vague claim such as "deep experience", so read each draft before sending it.
- It errs towards rejecting: an honest paraphrase that adds an unlisted name falls back to the plain draft.
- LLM-written drafts are tested with scripted model replies; I haven't measured how often a real model's draft passes.
- Scoring is keyword-based: it can't tell "Python required" from "Python nice to have".
- Salary is only scored when a board publishes it (most don't).
- PDF export isn't built yet; DOCX is accepted by every ATS I've checked.
