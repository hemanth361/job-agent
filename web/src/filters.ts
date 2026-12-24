// The jobs view's state lives in the address bar, so a filtered view can be bookmarked, reloaded or shared
// with yourself on another device. These helpers are pure: the round trip is unit-tested.

export const SORTS = ["score", "updated", "first_seen", "company"] as const;
export type Sort = (typeof SORTS)[number];

// Tabs over the lifecycle. "Closed out" collects every end state so the default views stay short.
export const TABS = [
  { id: "all", label: "All", statuses: [] },
  { id: "scored", label: "Scored", statuses: ["scored"] },
  { id: "tailored", label: "Tailored", statuses: ["tailored"] },
  { id: "applied", label: "Applied", statuses: ["applied"] },
  { id: "interviewing", label: "Interviewing", statuses: ["interviewing"] },
  { id: "offer", label: "Offer", statuses: ["offer"] },
  { id: "closed", label: "Closed out", statuses: ["rejected", "withdrawn", "skipped", "closed", "blocked"] },
] as const;
export type TabId = (typeof TABS)[number]["id"];

export const PAGE_SIZE = 50;

export interface Filters {
  tab: TabId;
  q: string;
  minScore: number | null;
  remote: boolean | null;
  sort: Sort;
  order: "asc" | "desc";
  page: number; // 0-based
}

export const DEFAULTS: Filters = {
  tab: "all", q: "", minScore: null, remote: null, sort: "score", order: "desc", page: 0,
};

function oneOf<T extends string>(value: string | null, allowed: readonly T[], fallback: T): T {
  return value !== null && (allowed as readonly string[]).includes(value) ? (value as T) : fallback;
}

function wholeNumber(value: string | null, min: number, max: number): number | null {
  if (value === null || !/^\d+$/.test(value)) return null;
  const n = Number(value);
  return n >= min && n <= max ? n : null;
}

/** Read filters from a location.search string. Anything malformed falls back to its default, never throws. */
export function fromSearch(search: string): Filters {
  const p = new URLSearchParams(search);
  const remote = p.get("remote");
  return {
    tab: oneOf(p.get("tab"), TABS.map((t) => t.id), DEFAULTS.tab),
    q: (p.get("q") ?? "").slice(0, 200),
    minScore: wholeNumber(p.get("min"), 0, 100),
    remote: remote === "1" ? true : remote === "0" ? false : null,
    sort: oneOf(p.get("sort"), SORTS, DEFAULTS.sort),
    order: oneOf(p.get("order"), ["asc", "desc"] as const, DEFAULTS.order),
    page: wholeNumber(p.get("page"), 1, 100000) !== null ? Number(p.get("page")) - 1 : 0,
  };
}

/** The inverse of fromSearch, leaving out defaults so a fresh view has a clean URL. Page is 1-based for people. */
export function toSearch(f: Filters): string {
  const p = new URLSearchParams();
  if (f.tab !== DEFAULTS.tab) p.set("tab", f.tab);
  if (f.q.trim()) p.set("q", f.q.trim());
  if (f.minScore !== null) p.set("min", String(f.minScore));
  if (f.remote !== null) p.set("remote", f.remote ? "1" : "0");
  if (f.sort !== DEFAULTS.sort) p.set("sort", f.sort);
  if (f.order !== DEFAULTS.order) p.set("order", f.order);
  if (f.page > 0) p.set("page", String(f.page + 1));
  const s = p.toString();
  return s ? `?${s}` : "";
}

/** Query string for GET /api/jobs. */
export function apiQuery(f: Filters): string {
  const p = new URLSearchParams();
  for (const s of TABS.find((t) => t.id === f.tab)?.statuses ?? []) p.append("status", s);
  if (f.q.trim()) p.set("q", f.q.trim());
  if (f.minScore !== null) p.set("min_score", String(f.minScore));
  if (f.remote !== null) p.set("remote", String(f.remote));
  p.set("sort", f.sort);
  p.set("order", f.order);
  p.set("limit", String(PAGE_SIZE));
  p.set("offset", String(f.page * PAGE_SIZE));
  return p.toString();
}

/** Any change but paging sends you back to page 1, so you never land on an empty page past the end. */
export function update(f: Filters, change: Partial<Filters>): Filters {
  const next = { ...f, ...change };
  if (!("page" in change)) next.page = 0;
  return next;
}
