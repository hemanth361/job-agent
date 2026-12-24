// Display helpers. Pure, so the edge cases are unit-tested rather than eyeballed.

/** "just now", "5m ago", "6h ago", "3d ago", then a date. Future times (clock skew) read as "just now". */
export function ago(iso: string, now: Date = new Date()): string {
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return "";
  const s = Math.floor((now.getTime() - then.getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  if (s < 86400 * 14) return `${Math.floor(s / 86400)}d ago`;
  return shortDate(iso);
}

/** "8 Dec 2026". Dates without a time are read as calendar days, not shifted by the viewer's time zone. */
export function shortDate(iso: string): string {
  const d = /^\d{4}-\d{2}-\d{2}$/.test(iso) ? new Date(`${iso}T00:00:00`) : new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

export function score(value: number | null): string {
  return value === null ? "–" : String(Math.round(value));
}

export function percent(value: number | null): string {
  return value === null ? "–" : `${Math.round(value * 100)}%`;
}

/** "1–50 of 428", "0 jobs". */
export function pageLabel(offset: number, count: number, total: number): string {
  if (total === 0) return "0 jobs";
  if (count === 0) return `0 of ${total}`;
  return `${offset + 1}–${offset + count} of ${total}`;
}

/** "linkedin-handoff" -> "Linkedin handoff". Status ids stay machine-shaped in the API. */
export function statusLabel(status: string): string {
  const words = status.replace(/[-_]+/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : status;
}

/** Status dots are the only colour in the chrome (content supplies colour, chrome stays monochrome). */
export function statusTone(status: string): "neutral" | "active" | "good" | "bad" | "muted" {
  if (status === "applied" || status === "interviewing") return "active";
  if (status === "offer") return "good";
  if (status === "rejected" || status === "blocked") return "bad";
  if (["withdrawn", "skipped", "closed"].includes(status)) return "muted";
  return "neutral";
}

/** Bar heights for the activity chart: scaled to the busiest day, a non-zero day is never drawn as empty. */
export function bars(values: number[], height: number): number[] {
  const max = Math.max(0, ...values);
  if (max === 0) return values.map(() => 0);
  return values.map((v) => (v <= 0 ? 0 : Math.max(2, Math.round((v / max) * height))));
}

/** Posting links come from third-party job boards: only http(s) may become a link, never javascript: or data:. */
export function safeUrl(url: string): string | null {
  try {
    const u = new URL(url);
    return u.protocol === "https:" || u.protocol === "http:" ? u.href : null;
  } catch {
    return null;
  }
}
