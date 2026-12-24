import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, api, timeZone, token, type Day, type JobDetail, type JobPage, type Run, type Summary } from "./api";
import { DEFAULTS, PAGE_SIZE, SORTS, TABS, apiQuery, fromSearch, toSearch, update, type Filters, type Sort } from "./filters";
import { ago, bars, pageLabel, percent, safeUrl, score, shortDate, statusLabel, statusTone } from "./format";

type View = "jobs" | "runs";

interface Loaded<T> { data: T | null; error: ApiError | null; loading: boolean }

/** Load on mount and whenever `deps` change; the latest request wins, older answers are dropped. */
function useLoad<T>(load: () => Promise<T>, deps: unknown[]): Loaded<T> {
  const [state, setState] = useState<Loaded<T>>({ data: null, error: null, loading: true });
  useEffect(() => {
    let live = true;
    setState((s) => ({ ...s, loading: true }));
    load().then(
      (data) => live && setState({ data, error: null, loading: false }),
      (err) => live && setState((s) => ({ data: s.data, error: toApiError(err), loading: false })),
    );
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return state;
}

function toApiError(err: unknown): ApiError {
  return err instanceof ApiError ? err : new ApiError(0, "can't reach the jobagent API: is `jobagent serve` running?");
}

function readView(search: string): View {
  return new URLSearchParams(search).get("view") === "runs" ? "runs" : "jobs";
}

export function App() {
  const [filters, setFilters] = useState<Filters>(() => fromSearch(location.search));
  const [view, setView] = useState<View>(() => readView(location.search));
  const [open, setOpen] = useState<string | null>(null);
  const [version, setVersion] = useState(0); // bumped after a write, so every panel reloads
  const [needToken, setNeedToken] = useState(false);

  useEffect(() => {
    const search = view === "runs" ? "?view=runs" : toSearch(filters);
    if (search !== location.search) history.replaceState(null, "", search || location.pathname);
  }, [filters, view]);

  useEffect(() => {
    const onPop = () => {
      setFilters(fromSearch(location.search));
      setView(readView(location.search));
    };
    addEventListener("popstate", onPop);
    return () => removeEventListener("popstate", onPop);
  }, []);

  const summary = useLoad(api.summary, [version, needToken]);
  const unauthorized = summary.error?.status === 401;
  useEffect(() => {
    if (summary.error?.status === 401) setNeedToken(true); // each failed attempt is a new error object
  }, [summary.error]);

  const changed = useCallback(() => setVersion((v) => v + 1), []);

  if (needToken) {
    return <TokenGate onSaved={() => setNeedToken(false)} rejected={unauthorized && !!token.get()} />;
  }

  return (
    <div className="app">
      <header className="nav">
        <div className="brand">jobagent</div>
        <nav className="tabs" aria-label="Views">
          {(["jobs", "runs"] as const).map((v) => (
            <button key={v} className={`tab${view === v ? " on" : ""}`} aria-pressed={view === v}
                    onClick={() => setView(v)}>
              {v === "jobs" ? "Jobs" : "Runs"}
            </button>
          ))}
        </nav>
        <LastRun summary={summary.data} />
      </header>
      {summary.error && !unauthorized && <p className="banner" role="alert">{summary.error.message}</p>}
      {view === "jobs" ? (
        <>
          <Overview summary={summary.data} version={version} />
          <FilterRow filters={filters} onChange={(c) => setFilters((f) => update(f, c))} />
          <JobsTable filters={filters} version={version} onOpen={setOpen}
                     onPage={(page) => setFilters((f) => update(f, { page }))} />
        </>
      ) : (
        <RunsTable version={version} />
      )}
      {open && <JobPanel jobKey={open} version={version} onClose={() => setOpen(null)} onChanged={changed} />}
    </div>
  );
}

function TokenGate({ onSaved, rejected }: { onSaved: () => void; rejected: boolean }) {
  const [value, setValue] = useState("");
  return (
    <main className="gate">
      <form onSubmit={(e) => {
        e.preventDefault();
        token.set(value.trim());
        onSaved();
      }}>
        <h1>API token</h1>
        <p className="meta">
          This tracker is served with <code>JOBAGENT_API_TOKEN</code> set. The token is kept in this tab only.
        </p>
        {rejected && <p className="error" role="alert">That token was not accepted.</p>}
        <div className="pair">
          <input aria-label="API token" type="password" autoComplete="off" value={value}
                 onChange={(e) => setValue(e.target.value)} />
          <button className="dark" type="submit" disabled={!value.trim()}>Unlock</button>
        </div>
      </form>
    </main>
  );
}

function LastRun({ summary }: { summary: Summary | null }) {
  const run = summary?.last_run;
  if (!run) return <div className="meta right">no runs yet</div>;
  return (
    <div className="meta right" title={run.error || undefined}>
      <span className={`dot ${run.status === "ok" ? "good" : "bad"}`} aria-hidden />
      last run {ago(run.finished_at)} · {run.status === "ok" ? `${run.tailored} tailored` : "failed"}
    </div>
  );
}

function Overview({ summary, version }: { summary: Summary | null; version: number }) {
  const activity = useLoad(() => api.activity(30, timeZone()), [version]);
  return (
    <section className="overview" aria-label="Overview">
      <dl className="funnel">
        {(summary?.funnel ?? []).map((s) => (
          <div key={s.stage} className="stat">
            <dt>{statusLabel(s.stage)}</dt>
            <dd data-testid={`funnel-${s.stage}`}>{s.jobs}</dd>
          </div>
        ))}
        <div className="stat">
          <dt>Response rate</dt>
          <dd data-testid="response-rate">{summary ? percent(summary.response_rate) : ""}</dd>
        </div>
      </dl>
      <Activity days={activity.data ?? []} />
    </section>
  );
}

const CHART_H = 40;

function Activity({ days }: { days: Day[] }) {
  const added = bars(days.map((d) => d.new), CHART_H);
  const applied = bars(days.map((d) => d.applied), CHART_H);
  const totalNew = days.reduce((n, d) => n + d.new, 0);
  const totalApplied = days.reduce((n, d) => n + d.applied, 0);
  const w = 6;
  return (
    <figure className="activity">
      <figcaption className="meta">
        30 days · <span className="key new" aria-hidden /> {totalNew} new · <span className="key applied" aria-hidden />{" "}
        {totalApplied} applied
      </figcaption>
      <svg viewBox={`0 0 ${days.length * (w + 2)} ${CHART_H}`} role="img" preserveAspectRatio="none"
           aria-label={`${totalNew} new jobs and ${totalApplied} applications in the last 30 days`}>
        {days.map((d, i) => (
          <g key={d.day}>
            <title>{`${shortDate(d.day)}: ${d.new} new, ${d.applied} applied`}</title>
            <rect className="new" x={i * (w + 2)} y={CHART_H - added[i]} width={w / 2} height={added[i]} />
            <rect className="applied" x={i * (w + 2) + w / 2} y={CHART_H - applied[i]} width={w / 2}
                  height={applied[i]} />
          </g>
        ))}
      </svg>
    </figure>
  );
}

const SORT_LABELS: Record<Sort, string> = {
  score: "Score", updated: "Last update", first_seen: "First seen", company: "Company",
};

function FilterRow({ filters, onChange }: { filters: Filters; onChange: (c: Partial<Filters>) => void }) {
  const [q, setQ] = useState(filters.q);
  useEffect(() => setQ(filters.q), [filters.q]);
  useEffect(() => {
    if (q === filters.q) return;
    const t = setTimeout(() => onChange({ q }), 250); // type freely; the list catches up a beat later
    return () => clearTimeout(t);
  }, [q, filters.q, onChange]);

  return (
    <section className="filters" aria-label="Filters">
      <div className="tabs" role="group" aria-label="Status">
        {TABS.map((t) => (
          <button key={t.id} aria-pressed={filters.tab === t.id}
                  className={`tab${filters.tab === t.id ? " on" : ""}`} onClick={() => onChange({ tab: t.id })}>
            {t.label}
          </button>
        ))}
      </div>
      <div className="controls">
        <input type="search" aria-label="Search company or title" placeholder="Company or title" value={q}
               maxLength={200} onChange={(e) => setQ(e.target.value)} />
        <select aria-label="Minimum score" value={filters.minScore ?? ""}
                onChange={(e) => onChange({ minScore: e.target.value === "" ? null : Number(e.target.value) })}>
          <option value="">Any score</option>
          <option value="70">Score ≥ 70</option>
          <option value="80">Score ≥ 80</option>
        </select>
        <select aria-label="Remote" value={filters.remote === null ? "" : filters.remote ? "1" : "0"}
                onChange={(e) => onChange({ remote: e.target.value === "" ? null : e.target.value === "1" })}>
          <option value="">Remote or not</option>
          <option value="1">Remote</option>
          <option value="0">On-site / hybrid</option>
        </select>
        <select aria-label="Sort by" value={filters.sort} onChange={(e) => onChange({ sort: e.target.value as Sort })}>
          {SORTS.map((s) => <option key={s} value={s}>{SORT_LABELS[s]}</option>)}
        </select>
        <button className="square" aria-label={filters.order === "desc" ? "Descending" : "Ascending"}
                title="Flip order" onClick={() => onChange({ order: filters.order === "desc" ? "asc" : "desc" })}>
          {filters.order === "desc" ? "↓" : "↑"}
        </button>
        {(filters.tab !== DEFAULTS.tab || filters.q || filters.minScore !== null || filters.remote !== null) && (
          <button className="plain" onClick={() => {
            setQ(""); // also drops a search still waiting on its debounce
            onChange({ ...DEFAULTS });
          }}>Clear</button>
        )}
      </div>
    </section>
  );
}

function JobsTable({ filters, version, onOpen, onPage }: {
  filters: Filters; version: number; onOpen: (key: string) => void; onPage: (page: number) => void;
}) {
  const query = apiQuery(filters);
  const page = useLoad<JobPage>(() => api.jobs(query), [query, version]);
  const data = page.data;
  return (
    <main className="list" aria-busy={page.loading}>
      {page.error && page.error.status !== 401 && <p className="banner" role="alert">{page.error.message}</p>}
      <table className="jobs">
        <thead>
          <tr>
            <th className="num">Score</th>
            <th>Role</th>
            <th>Status</th>
            <th className="hide-sm">Source</th>
            <th className="hide-sm">Remote</th>
            <th className="hide-sm">Updated</th>
          </tr>
        </thead>
        <tbody>
          {data?.items.map((j) => (
            <tr key={j.key} data-key={j.key}>
              <td className="num">{score(j.score)}</td>
              <td>
                <button className="row-link" onClick={() => onOpen(j.key)}>
                  <span className="company">{j.company}</span>
                  <span className="title">{j.title}</span>
                </button>
              </td>
              <td><Status status={j.status} /></td>
              <td className="hide-sm meta">{j.source}</td>
              <td className="hide-sm meta">{j.remote ? "Remote" : "On-site"}</td>
              <td className="hide-sm meta">{ago(j.updated_at)}</td>
            </tr>
          ))}
          {!page.loading && data?.items.length === 0 && (
            <tr><td colSpan={6} className="empty">No jobs match these filters.</td></tr>
          )}
        </tbody>
      </table>
      {data && (
        <div className="pager">
          <span className="meta" data-testid="page-label">{pageLabel(data.offset, data.items.length, data.total)}</span>
          <button className="square" aria-label="Previous page" disabled={filters.page === 0}
                  onClick={() => onPage(filters.page - 1)}>‹</button>
          <button className="square" aria-label="Next page" disabled={data.offset + PAGE_SIZE >= data.total}
                  onClick={() => onPage(filters.page + 1)}>›</button>
        </div>
      )}
    </main>
  );
}

function Status({ status }: { status: string }) {
  return (
    <span className="status" data-status={status}>
      <span className={`dot ${statusTone(status)}`} aria-hidden />
      {statusLabel(status)}
    </span>
  );
}

function JobPanel({ jobKey, version, onClose, onChanged }: {
  jobKey: string; version: number; onClose: () => void; onChanged: () => void;
}) {
  const job = useLoad<JobDetail>(() => api.job(jobKey), [jobKey, version]);
  const all = useLoad(api.statuses, []);
  const [note, setNote] = useState("");
  const [other, setOther] = useState("");
  const [busy, setBusy] = useState(false);
  const [conflict, setConflict] = useState<{ status: string; message: string } | null>(null);
  const [error, setError] = useState("");

  const panel = useRef<HTMLElement>(null);

  // A modal owns the keyboard: focus moves in, Tab cycles inside, and closing gives focus back to the row.
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    panel.current?.focus();
    return () => before?.focus();
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") return onClose();
      if (e.key !== "Tab" || !panel.current) return;
      const stops = [...panel.current.querySelectorAll<HTMLElement>(
        "a[href], button:not(:disabled), select, textarea, input")];
      const first = stops[0];
      const last = stops[stops.length - 1];
      const at = document.activeElement;
      const outside = !panel.current.contains(at);
      if (e.shiftKey ? at === first || at === panel.current || outside : at === last || outside) {
        e.preventDefault();
        (e.shiftKey ? last : first)?.focus();
      }
    };
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => {
    setConflict(null);
    setError("");
    setOther("");
  }, [jobKey]);

  async function move(status: string, force = false) {
    setBusy(true);
    setError("");
    try {
      await api.setStatus(jobKey, status, note.trim(), force);
      setNote("");
      setOther("");
      setConflict(null);
      onChanged();
    } catch (err) {
      const e = toApiError(err);
      if (e.status === 409) setConflict({ status, message: e.message });
      else setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  const j = job.data;
  const others = Object.keys(all.data ?? {}).filter((s) => j && s !== j.status && !j.next.includes(s));

  return (
    <div className="scrim" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <aside ref={panel} tabIndex={-1} className="panel" role="dialog" aria-modal="true" aria-label={j ? `${j.company}: ${j.title}` : "Job"}>
        <div className="panel-head">
          <span className="meta">{j ? `first seen ${shortDate(j.first_seen)}` : ""}</span>
          <button className="square" aria-label="Close" onClick={onClose}>×</button>
        </div>
        {job.error && <p className="error" role="alert">{job.error.message}</p>}
        {j && (
          <>
            <h2>{j.title}</h2>
            <p className="company-line">{j.company}</p>
            <dl className="kv">
              <div><dt>Score</dt><dd>{score(j.score)}</dd></div>
              <div><dt>Status</dt><dd><Status status={j.status} /></dd></div>
              <div><dt>Source</dt><dd>{j.source}</dd></div>
              <div><dt>Remote</dt><dd>{j.remote ? "Yes" : "No"}</dd></div>
              <div><dt>Updated</dt><dd>{ago(j.updated_at)}</dd></div>
              <div><dt>Key</dt><dd><code>{j.key}</code></dd></div>
            </dl>
            {j.notes && <p className="notes">{j.notes}</p>}

            <section className="move" aria-label="Move">
              <h3>Move to</h3>
              <textarea aria-label="Note for this move" placeholder="Note (optional): who replied, next step…"
                        value={note} maxLength={2000} onChange={(e) => setNote(e.target.value)} />
              <div className="moves">
                {j.next.length === 0 && <span className="meta">End state: no further moves.</span>}
                {j.next.map((s) => (
                  <button key={s} className="tab" disabled={busy} onClick={() => move(s)}>{statusLabel(s)}</button>
                ))}
              </div>
              {others.length > 0 && (
                <div className="pair">
                  <select aria-label="Other status" value={other} onChange={(e) => {
                    setOther(e.target.value);
                    setConflict(null);
                  }}>
                    <option value="">Other status…</option>
                    {others.map((s) => <option key={s} value={s}>{statusLabel(s)}</option>)}
                  </select>
                  <button className="tab" disabled={!other || busy} onClick={() => move(other)}>Move</button>
                </div>
              )}
              {conflict && (
                <div className="conflict" role="alert">
                  <p>{conflict.message}</p>
                  <button className="dark" disabled={busy} onClick={() => move(conflict.status, true)}>
                    Force move to {statusLabel(conflict.status)}
                  </button>
                </div>
              )}
              {error && <p className="error" role="alert">{error}</p>}
            </section>

            <section aria-label="History">
              <h3>History</h3>
              <ol className="history">
                {[...j.history].reverse().map((e, i) => (
                  <li key={`${e.at}-${i}`}>
                    <Status status={e.status} />
                    <span className="meta" title={new Date(e.at).toLocaleString()}>{ago(e.at)}</span>
                    {e.note && <p className="note">{e.note}</p>}
                  </li>
                ))}
              </ol>
            </section>

            {safeUrl(j.url) ? (
              <a className="cta" href={safeUrl(j.url)!} target="_blank" rel="noopener noreferrer">Open posting ↗</a>
            ) : (
              <p className="meta">No usable link was stored for this posting.</p>
            )}
          </>
        )}
      </aside>
    </div>
  );
}

function RunsTable({ version }: { version: number }) {
  const runs = useLoad<Run[]>(() => api.runs(30), [version]);
  return (
    <main className="list">
      {runs.error && runs.error.status !== 401 && <p className="banner" role="alert">{runs.error.message}</p>}
      <table className="jobs runs">
        <thead>
          <tr>
            <th>Started</th>
            <th>Status</th>
            <th className="num">Fetched</th>
            <th className="num">Relevant</th>
            <th className="num">Tailored</th>
            <th className="hide-sm">Sources</th>
            <th className="hide-sm">Trigger</th>
          </tr>
        </thead>
        <tbody>
          {runs.data?.map((r) => (
            <tr key={r.id}>
              <td title={new Date(r.started_at).toLocaleString()}>{ago(r.started_at)}</td>
              <td title={r.error || undefined}>
                <span className="status"><span className={`dot ${r.status === "ok" ? "good" : "bad"}`} aria-hidden />
                  {r.status === "ok" ? "OK" : "Failed"}</span>
              </td>
              <td className="num">{r.fetched}</td>
              <td className="num">{r.relevant}</td>
              <td className="num">{r.tailored}</td>
              <td className="hide-sm meta">{r.sources.join(", ")}</td>
              <td className="hide-sm meta">{r.trigger}</td>
            </tr>
          ))}
          {runs.data?.length === 0 && <tr><td colSpan={7} className="empty">No runs logged yet.</td></tr>}
        </tbody>
      </table>
    </main>
  );
}
