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
    SC --> DG[digest.md]
    SC --> ST[(tracker<br/>CSV, or SQLite / Postgres:<br/>jobs · status history · runs)]
    R --> DG
    DG --> H((human applies))
    H -->|jobagent status KEY applied| ST
    W[worker<br/>daily at 09:00 IST<br/>lease · retries] -->|runs pipeline| D
    ST -->|last successful run| W
    DG -->|digest.json| TG[Telegram bot<br/>summary to your chat<br/>alert when retries run out]
    W -.->|gave up today| TG
    ST <-->|jobs · history · funnel · runs<br/>status changes, same lifecycle rules| API[jobagent serve<br/>FastAPI JSON API]
    API --> UI[web dashboard<br/>React, same origin]
```

![Dashboard: funnel, 30-day activity and the job list (fictional demo data)](docs/dashboard.png)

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
| Store | Optional SQLite or Postgres tracker (`--db`): every job, each status it has had, and a row per run. `jobagent status <key> interviewing` moves a job along `scored → tailored → applied → interviewing → offer`; an illegal jump such as `rejected → applied` needs `--force` and is logged | A CSV can say where a job is, not how it got there. The same database feeds the scheduled worker and the dashboard API |
| Migrations | Alembic, applied automatically when the store opens; a database from before migrations existed is recognised and upgraded in place | A test compares the migrated schema with the one the code uses, so a column added without a migration fails CI |
| Worker | `jobagent worker` runs the pipeline daily at a local time. A slot is due until a successful run (manual or scheduled) starts after it, so a late start or a laptop asleep at 09:00 catches up at once. Failures are logged with the error and retried twice, 15 min apart, then it waits for tomorrow. A lease row keeps two workers from running at once and expires on its own if one dies | State lives in the run log, not in the process: `--once` from cron or Task Scheduler every hour behaves the same as a long-running worker |
| Telegram | `--telegram` on `run` or `worker` sends a short summary (counts, the jobs at ≥ 70 with links, how many have funding signals or skill gaps) to your own chat through a bot; the worker also sends one alert when a day's retries run out. Built from a `digest.json` the pipeline writes next to `digest.md`, as Telegram HTML with every value escaped; long digests split at line ends under the 4,096-character limit. Rate limits wait as told (up to 60 s), 5xx is retried, 4xx fails at once, and the bot token is redacted from every error | You see the day's best roles on your phone without opening a file. It carries only what's already public in the postings: never resume text, drafts or file paths. A failed delivery is logged and doesn't fail the run, because a re-run would find nothing new |
| Dashboard API | `jobagent serve` puts a JSON API (OpenAPI docs at `/docs`) over the store: jobs with filter, search, sort and paging; one job with its history and the moves it may make; status changes; a funnel (tracked → tailored → applied → interviewing → offer) with response rate; per-day activity in your time zone; the run log | Every write goes through the same `Store.set_status` as the CLI, so an illegal jump is a 409 unless `force` is sent. It binds to 127.0.0.1, and refuses any other address unless `JOBAGENT_API_TOKEN` is set, which then guards every route except `/api/health`: the tracker is personal data |
| De-dupe | A job is "seen" if the company and title match, *or* it has the same posting URL after tracking parameters are stripped | A role retitled on the same page used to come back as new. Placeholder URLs from manual rows ("naukri.com") never match |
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

Sixth check (2026-12-17), after adding the database store, deterministic mode, on a local PostgreSQL 16:

| Metric | Value |
|---|---|
| Rows in my real tracker.csv imported / exported back | 388 / 388, 0 field differences, on SQLite and Postgres |
| Importing the same file a second time | 388 rows skipped, nothing duplicated |
| Real-posting URLs the key-only de-dupe had missed | 6: one role retitled on the same page, five LinkedIn jobs logged twice by hand |
| Placeholder URL that the first version wrongly treated as a posting | 1 (`linkedin.com/jobs-tracker?stage=applied`); fixed, now a test case |
| Live run into Postgres | 2,079 fetched → 107 relevant → 11 tailored in 15 s; a same-day re-run tailored 0 |
| Store tests | 46, run against both SQLite and Postgres (Postgres 16 service container in CI) |

Only counts from the real tracker go in this README; the file itself stays on my machine.

Seventh check (2026-12-17), after adding migrations and the worker, on a local PostgreSQL 16:

| Metric | Value |
|---|---|
| Two `worker --once` processes started 2 s apart on one database | first ran (2,077 fetched → 107 relevant → 11 tailored in 15 s); second saw the lease and backed off; a third call was idle |
| Databases written by the previous release (SQLite and Postgres), opened by this one | stamped at 0001, upgraded to 0002, job and run rows kept; old runs read as `ok` / `manual` |
| Migration 0001 vs the schema the previous release created | no differences on either database |
| Deliberately broken versions of the code run against the new tests | 8 of 8 caught (lease renewal, rollback of a failed run, due-time boundary, give-up, lease release, sleep cap, unmigrated column, failed runs counted as ok) |
| Tests | 282 passing, 0 skipped with Postgres; new worker and migration tests run on both databases |

Eighth check (2026-12-20), the Telegram digest, built from a live run (no LLM):

| Metric | Value |
|---|---|
| Live run | 2,059 fetched → 111 relevant & new → 13 at ≥ 70 (3 at ≥ 80) in 14 s |
| Message for that run (`notify --dry-run`) | 2,146 characters, one message: 10 jobs listed + "and 3 more", 4 funding signals, 10 with skill gaps; every count equal to `digest.md` |
| Bug found by that dry run | printing the message crashed on a Windows console (cp1252 can't encode ≥ or ⭐); fixed, with a test |
| Deliberately broken versions of the new code | 2 of the first 6 survived (token left in connection-error messages; a job exactly at 70 dropped); tests tightened, then 7 of 7 caught |
| Real delivery to Telegram | not yet: needs a bot token. All HTTP behaviour is tested with scripted replies |

Ninth check (2026-12-24), the web dashboard, driven by headless Chromium on a Windows laptop:

| Metric | Value |
|---|---|
| Copy of my real tracker, served by `jobagent serve` | 446 jobs; funnel, total and three status tabs all equal to the API's numbers; 0 console errors |
| Page load to 50 rows drawn (20 loads, local) | p50 71 ms, max 169 ms |
| Script size | 162 kB (52 kB gzipped), no third-party requests; the CSP allows none |
| Browser tests | 13, against a real server and SQLite file (one cuts the API off on purpose) |
| Deliberately broken versions of the UI | 7 of 7 caught (unsafe link, lost keyboard focus, stale panels, always-forced move, ...) |
| Bugs found on the way | a posting's `javascript:` URL would have become a link; "Clear" lost to a search still being typed; the "Open posting" button was squashed in a full panel. All fixed, each with a test |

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

Keep the tracker in a database instead of `out/tracker.csv` (optional):

```bash
pip install -e ".[db]"
export JOBAGENT_DB_URL=sqlite:///jobs.db            # or postgresql://user:pass@127.0.0.1:5432/jobagent
python -m jobagent import-csv out/tracker.csv       # once, keeps every row as history; safe to repeat
python -m jobagent run --profile profile.yaml --out out --no-llm
python -m jobagent status 3f2a9c applied --note "company site"   # 6+ characters of the key
python -m jobagent history 3f2a9c
python -m jobagent summary                          # jobs per status, last runs
python -m jobagent export-csv tracker.csv           # same columns as before
python -m jobagent worker --profile profile.yaml --out out --at 09:00 --tz Asia/Kolkata   # daily; Ctrl+C stops
python -m jobagent worker --profile profile.yaml --out out --once   # from cron / Task Scheduler, e.g. hourly
```

Daily digest on Telegram (optional): create a bot with @BotFather, send it any message, then read your chat id from `https://api.telegram.org/bot<token>/getUpdates`.

```bash
export TELEGRAM_BOT_TOKEN=123456:ABC...  TELEGRAM_CHAT_ID=987654321
python -m jobagent notify out/2026-12-20/digest.json --dry-run   # see the message first
python -m jobagent run --profile profile.yaml --out out --telegram
python -m jobagent worker --profile profile.yaml --out out --once --telegram
```

Web dashboard (optional, needs Node 18+ once to build it):

```bash
pip install -e ".[db,api]"
cd web && npm ci && npm run build && cd ..
python -m jobagent serve --db jobs.db               # open http://127.0.0.1:8000
```

Funnel, activity, filters that live in the URL, and a panel per job with its history and allowed moves. An illegal move shows the API's reason and needs a second click to force. With `JOBAGENT_API_TOKEN` set, the page asks for the token and keeps it in that tab only.

![Job panel: details, allowed moves and status history (fictional demo data)](docs/dashboard-job.png)

For UI work, run `npm run dev` in `web/` next to `jobagent serve`; it proxies `/api`.

The API behind it:

```bash
pip install -e ".[db,api]"
python -m jobagent serve --db jobs.db --port 8000   # http://127.0.0.1:8000/docs
curl "http://127.0.0.1:8000/api/jobs?status=tailored&min_score=70&sort=score"
curl -X POST http://127.0.0.1:8000/api/jobs/3f2a9c/status -H "Content-Type: application/json" \
     -d '{"status": "applied", "note": "company site"}'      # 409 if the lifecycle doesn't allow it
```

| Route | Returns |
|---|---|
| `GET /api/jobs` | `status` (repeatable), `q`, `min_score`, `remote`, `sort` (score · updated · first_seen · company), `order`, `limit` ≤ 200, `offset` → `{total, items}` |
| `GET /api/jobs/{key}` | job + `history` + `next` (moves allowed without force); 6+ characters of the key |
| `POST /api/jobs/{key}/status` | `{status, note, force}` → updated job; 404 unknown key, 409 illegal or same status, 422 unknown status |
| `GET /api/summary` | totals per status, funnel, response rate, last run |
| `GET /api/activity?days=30&tz=Asia/Kolkata` | one row per local day: new jobs, applied, interviewing, rejected |
| `GET /api/runs`, `/api/statuses`, `/api/health` | run log, the lifecycle map, liveness |

Measured on a copy of my real 428-job tracker (SQLite, one uvicorn worker, Windows laptop): 200 requests from 16 threads across jobs, summary, activity and search, all 200, p50 139 ms, p95 283 ms. Local checks, not a benchmark.

The schema migrates itself when any command opens the database. `summary` shows each run's trigger (`manual` or `worker`) and the error of any failed run.

LLM tailoring (optional): set `GEMINI_API_KEY` and/or `ANTHROPIC_API_KEY`. The chain order comes from `JOBAGENT_LLM_CHAIN` (default `gemini,claude`); models come from `JOBAGENT_GEMINI_MODEL` and `JOBAGENT_CLAUDE_MODEL`.

```bash
pytest -q && ruff check .
```

Browser tests (skipped unless the dashboard is built and these are installed):

```bash
pip install -e ".[dev,db,api,e2e]" && playwright install chromium
cd web && npm test && npm run build && cd ..
JOBAGENT_E2E=1 pytest -q tests/test_dashboard.py    # =1 fails instead of skipping
```

## Roadmap

- [x] Discover → score → tailor → digest, with an LLM failover chain and a fact guard
- [x] Cover notes and recruiter emails drafted per job (same fact guard)
- [x] Company career pages through the public Greenhouse, Lever and Ashby job APIs
- [x] PDF resume next to the DOCX, tested by extracting its text
- [ ] More sources: Wellfound, Instahyre
- [x] Funding-signal boost: rank recently funded startups higher, quoting the evidence
- [x] SQLite / Postgres store: status lifecycle with history, run log, CSV import and export
- [x] Alembic migrations + scheduled worker (daily slot, catch-up, retries, single-runner lease)
- [x] Telegram daily digest (summary after each run, alert when the worker gives up for the day)
- [x] Dashboard API: jobs, history, status changes with lifecycle rules, funnel, activity, runs (FastAPI, token-guarded off loopback)
- [x] Web dashboard on that API (React + Vite, static files served by `jobagent serve`; no Node server to run)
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
- The worker runs in one process at one time per database; it is not a queue. If the database itself goes away mid-run, the worker exits (restart it from Task Scheduler / systemd) instead of retrying.
- Telegram delivery isn't recorded in the run log: a failed send is in the worker's log only (`notify` resends a day's digest).
- A manual `run` doesn't take the worker's lease, so starting one by hand while the worker is mid-run can tailor the same job twice.
- A job is new again if its company *and* title change *and* its URL does too.
- The funnel counts a job at a stage if it ever had that status or a later one; rejected and withdrawn count as applied (a CSV import keeps only the latest status). Older free-form statuses such as `linkedin-handoff` count as tracked only.
- Activity buckets status changes by your local day, but "new" uses the stored first-seen date, which the pipeline records in UTC.
- The dashboard has no tab for free-form statuses from an imported CSV (`linkedin-handoff`, for example); those jobs are under All and in search.
- The dashboard doesn't refresh itself: reload to see what a worker run added.
- The API has one shared token, not user accounts. It is meant for one person on their own machine or behind their own proxy.
- Only the top `--limit` jobs (30) of a run are recorded, so lower-ranked jobs are reconsidered the next day, the same as with the CSV.
- A resume that doesn't fit two pages at 9 pt is left longer and flagged in the digest, not cut.
