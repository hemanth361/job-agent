// Typed client for the jobagent API (jobagent/api.py). Same origin: `jobagent serve` serves these files, and
// the Vite dev server proxies /api to it.

export interface Job {
  key: string;
  company: string;
  title: string;
  url: string;
  source: string;
  score: number | null;
  remote: boolean;
  status: string;
  notes: string;
  first_seen: string;
  updated_at: string;
}

export interface JobEvent { at: string; status: string; note: string }
export interface JobDetail extends Job { history: JobEvent[]; next: string[] }
export interface JobPage { total: number; limit: number; offset: number; items: Job[] }

export interface Run {
  id: number;
  started_at: string;
  finished_at: string;
  fetched: number;
  relevant: number;
  tailored: number;
  sources: string[];
  status: string;
  trigger: string;
  error: string;
}

export interface Summary {
  total: number;
  by_status: Record<string, number>;
  funnel: { stage: string; jobs: number }[];
  response_rate: number | null;
  last_run: Run | null;
  last_ok_run: string | null;
}

export interface Day { day: string; new: number; applied: number; interviewing: number; rejected: number }

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

const TOKEN_KEY = "jobagent.token";

/** The token stays in this tab's sessionStorage only: closing the tab forgets it. */
export const token = {
  get: (): string => sessionStorage.getItem(TOKEN_KEY) ?? "",
  set: (value: string) => (value ? sessionStorage.setItem(TOKEN_KEY, value) : sessionStorage.removeItem(TOKEN_KEY)),
};

/** FastAPI errors carry `detail` as a string, or as a list of {msg} for validation errors. */
export function errorMessage(status: number, body: unknown): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail) && detail.length) {
    return detail.map((d) => (d as { msg?: string }).msg ?? String(d)).join("; ");
  }
  return `request failed (${status})`;
}

export type Fetch = (input: string, init?: RequestInit) => Promise<Response>;

export async function request<T>(path: string, init: RequestInit = {}, fetcher: Fetch = fetch,
                                 bearer: string = token.get()): Promise<T> {
  const headers = new Headers(init.headers);
  if (bearer) headers.set("Authorization", `Bearer ${bearer}`);
  if (init.body) headers.set("Content-Type", "application/json");
  const res = await fetcher(path, { ...init, headers });
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new ApiError(res.status, errorMessage(res.status, body));
  return body as T;
}

export const api = {
  summary: () => request<Summary>("/api/summary"),
  jobs: (query: string) => request<JobPage>(`/api/jobs?${query}`),
  job: (key: string) => request<JobDetail>(`/api/jobs/${encodeURIComponent(key)}`),
  activity: (days: number, tz: string) =>
    request<Day[]>(`/api/activity?days=${days}&tz=${encodeURIComponent(tz)}`),
  runs: (limit = 20) => request<Run[]>(`/api/runs?limit=${limit}`),
  statuses: () => request<Record<string, string[]>>("/api/statuses"),
  setStatus: (key: string, status: string, note: string, force: boolean) =>
    request<JobDetail>(`/api/jobs/${encodeURIComponent(key)}/status`, {
      method: "POST",
      body: JSON.stringify({ status, note, force }),
    }),
};

/** The viewer's IANA zone for the activity chart, falling back to the API's default. */
export function timeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Kolkata";
  } catch {
    return "Asia/Kolkata";
  }
}
