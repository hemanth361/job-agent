# Job Agent

![CI](https://github.com/hemanth361/job-agent/actions/workflows/ci.yml/badge.svg)

**Finds fresh SDET / QA automation / AI-evaluation roles, scores them against my profile, and writes a tailored resume, cover note and recruiter email for every good match. A human applies.**

I built this for my own job search. The design choices are the ones I'd want in any production agent: deterministic where it can be, an LLM only where it adds value, a guard rail between the model and anything it writes, and no automated actions on third-party accounts.

```mermaid
flowchart LR
    S[Public job APIs<br/>RemoteOK · Remotive · Himalayas] --> D
    B[Company career pages<br/>Greenhouse · Lever · Ashby] --> D[discover<br/>dedupe across boards]
    D --> F[relevance gate<br/>software QA only]
    F --> SC[score 0-100<br/>explainable weights]
    SC -->|≥ 70| T[tailor<br/>Gemini → Claude → deterministic]
    T --> G[fact guard<br/>revert invented facts]
    G --> R[resume.pdf + resume.docx]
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
| Company boards | Reads every open role from 29 company career pages through their ATS's public JSON API; configurable in the profile | Roles come straight from the employer, with the full requirements text. Same title in several cities: the copy I can work in is kept |
| Relevance gate | Keeps software QA/SDET/eval roles; drops SRE, people-manager and native-speaker annotation gigs, and "Supplier Quality Engineer"-type manufacturing roles | First live run showed `quality` alone matched footwear and metallurgy jobs |
| Score | skills 40 · experience 20 · salary 15 · company 10 · location 10 · recency 5 | Deterministic and free, so it runs on every job daily; every point is explainable in the digest |
| Funding signal | Adds up to 4 points (company component) when the posting says the company raised money ("We've raised $460M") or names its investors, or when you list a dated round in the profile; the digest quotes the sentence | Funded companies have hiring budget. Only first-person claims count, an amount needs a currency, and a raise older than 18 months is ignored |
| Location cap | Remote roles closed to India, and on-site roles abroad that don't offer a visa, are capped at 50 | They need work authorisation I don't have; tailoring for them wastes time |
| Tailor | LLM reorders and rewords bullets, skills and summary to mirror the posting | Cheap model first (Gemini), Claude as fallback, deterministic keyword ranking if both are down |
| Fact guard | Reverts any change that adds a number, a skill or a project not in the base profile; drops projects whose GitHub repo 404s | An LLM editing a resume will eventually invent a metric. The guard makes that impossible to ship |
| Outreach | Drafts a cover note and a short recruiter email; greeting, links, notice period and signature are added by code | Contact details never reach the LLM, and nothing is ever sent |
| Evidence guard | Every paragraph cites the profile facts it uses, and is checked against *those* facts only; one failure and the whole document falls back to the deterministic draft | Prose embellishes more easily than a resume: "21%" is true of the load tests and false of the framework |
| Skill gaps | Digest lists what a posting asks for that the profile lacks | Tells me what to prepare, instead of letting a draft paper over it |
| Output | Single-column PDF and DOCX resume per job, built from one shared content list, a ranked digest, and a CSV tracker that de-dupes across days | Human-in-the-loop first; auto-apply is deliberately not implemented |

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
| Unit tests at that point | 104 passing |

That matcher bug is worth a note: unanchored patterns let `rag` match "cove**rag**e" and `pact` match "im**pact**". I found it while building the guard, which uses the same matcher.

Third live run (2026-12-13), after adding company boards, deterministic mode:

| Metric | 3 job boards only | With 29 company boards |
|---|---|---|
| Unique jobs fetched | 208 | 2,117 |
| Relevant after the gate | 68 | 117 |
| Scored ≥ 70 | 10 | 24 |

- All 29 boards answered, and fetching their 2,287 postings took 8 s.
- The stricter gate removed 4 of the 14 roles that had scored ≥ 70 on the job boards. All 4 were annotation gigs such as "Italian Audio Evaluations Specialist".
- Reading the first ranking by hand showed an engineering-manager role at 85 and an on-site role labelled "Remote". Reviewing the location rules turned up three more: "Indiana" matched `india`, "Malaysia" matched `asia`, and "US Remote" counted as open to everyone. Each is now a test case.

Fourth live run (2026-12-14), after adding PDF export, deterministic mode:

| Metric | Value |
|---|---|
| Unique jobs / relevant and new / scored ≥ 70 | 2,085 / 114 / 23 |
| PDFs written | 23 of 23, two pages each, 29 KB |
| Text read back from each PDF vs its DOCX | same content and order; the only difference is `→`, written as `->` |

Reading the PDFs back paid off before release: the PDF library stores `•` as byte 0x7F in its built-in fonts, so a parser saw a control character in front of every bullet. The page looked perfect. Bullets now use an embedded font, and a test rejects control characters. (One of the 29 boards timed out during this run and was skipped, as designed.)

Fifth live run (2026-12-15), after adding the funding signal, deterministic mode:

| Metric | Value |
|---|---|
| Unique jobs / relevant / scored ≥ 70 | 2,092 / 108 / 20 |
| Relevant jobs whose posting makes a funding claim | 12 (7 companies: 2 "raised", 5 "backed by investors") |
| Flagged sentences that, read by hand, weren't a funding claim | 0 of 7 |
| Look-alike correctly ignored | "backed by over 20 patents" |
| Jobs the boost moved across the 70 line | 0 |

The boost is worth at most 4 of 100 points by design (the company weight was fixed at 10), so on this run it reordered the list but never decided whether a resume got tailored. Before release I ran the tests against two broken versions of the matcher; both slipped past the first draft of the tests, which now include a sentence for each.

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
- [x] Company career pages through the public Greenhouse, Lever and Ashby job APIs
- [x] PDF resume next to the DOCX, tested by extracting its text
- [ ] More sources: Wellfound, Instahyre
- [x] Funding-signal boost: rank recently funded startups higher, quoting the evidence
- [ ] Postgres + scheduled worker + web dashboard + Telegram daily digest
- [ ] Optional auto-apply behind a flag, only on low-risk portals, never LinkedIn

## Known limitations

- The evidence guard checks numbers, skills, names, links and seniority words. It can't judge tone or a vague claim such as "deep experience", so read each draft before sending it.
- It errs towards rejecting: an honest paraphrase that adds an unlisted name falls back to the plain draft.
- LLM-written drafts are tested with scripted model replies; I haven't measured how often a real model's draft passes.
- Scoring is keyword-based: it can't tell "Python required" from "Python nice to have".
- The built-in company list is hand-picked, and a company that changes ATS drops out with a logged warning until its id is updated.
- Visa offers are read from wording, so an unusual phrasing is treated as "no visa".
- The funding signal only sees what a posting says about itself. Most postings say nothing, so a missing signal means "unknown", not "unfunded"; list rounds you know of under `preferences.funding`.
- Salary is only scored when a board publishes it (most don't).
- PDFs cover Western European text. A name or bullet in another script (Devanagari, for example) gets no PDF; the digest says so and the DOCX is still written.
- PDF text is checked with the pypdf extractor, not inside a commercial ATS.
- A resume that doesn't fit two pages at 9 pt is left longer and flagged in the digest, not cut.
