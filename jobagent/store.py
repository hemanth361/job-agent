"""The tracker in a database: SQLite for one machine, Postgres for the scheduled worker and dashboard.

Same three calls as the CSV tracker (seen / add / save) so the pipeline doesn't care which one it has,
plus what a CSV can't do well: a status history per job, a log of every run, and status changes
that follow the real application lifecycle.
"""
from __future__ import annotations

import csv
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    func,
    insert,
    select,
    update,
)

from jobagent.models import Job, posting_url

# Where a job can go next. Statuses outside this map (older CSV rows such as "linkedin-handoff")
# are kept as written and may move to any known status.
TRANSITIONS: dict[str, set[str]] = {
    "scored": {"tailored", "applied", "skipped", "blocked", "closed"},
    "tailored": {"applied", "skipped", "blocked", "closed"},
    "blocked": {"applied", "skipped", "closed"},
    "applied": {"interviewing", "rejected", "withdrawn", "closed"},
    "interviewing": {"offer", "rejected", "withdrawn"},
    "offer": {"withdrawn"},
    "rejected": set(), "withdrawn": set(), "skipped": set(), "closed": set(),
}
STATUSES = tuple(TRANSITIONS)
CSV_FIELDS = ["date", "key", "company", "role", "url", "source", "score", "remote", "status", "notes"]

meta = MetaData()
jobs_t = Table(
    "jobs", meta,
    Column("key", String(16), primary_key=True),
    Column("company", String(300), nullable=False),
    Column("title", String(300), nullable=False),
    Column("url", Text, nullable=False, default=""),
    Column("url_key", Text, index=True),  # NULL when the url isn't a specific posting
    Column("source", String(120), nullable=False, default=""),
    Column("score", Float),
    Column("remote", Boolean, nullable=False, default=False),
    Column("status", String(40), nullable=False),
    Column("notes", Text, nullable=False, default=""),
    Column("first_seen", Date, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
events_t = Table(
    "events", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("job_key", String(16), ForeignKey("jobs.key"), nullable=False, index=True),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("status", String(40), nullable=False),
    Column("note", Text, nullable=False, default=""),
)
runs_t = Table(
    "runs", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True), nullable=False),
    Column("fetched", Integer, nullable=False),
    Column("relevant", Integer, nullable=False),
    Column("tailored", Integer, nullable=False),
    Column("sources", Text, nullable=False, default=""),
)


class StatusError(ValueError):
    pass


def engine_url(url: str) -> str:
    """postgresql://… -> psycopg 3 driver; a bare file path -> SQLite."""
    if url.startswith(("postgresql://", "postgres://")):
        return "postgresql+psycopg://" + url.split("://", 1)[1]
    if "://" not in url:
        return f"sqlite:///{Path(url).as_posix()}"
    return url


def now() -> datetime:
    return datetime.now(timezone.utc)


class Store:
    def __init__(self, url: str):
        self.engine = create_engine(engine_url(url), future=True)
        meta.create_all(self.engine)
        self.conn = self.engine.connect()
        self.tx = self.conn.begin()
        self._added = 0

    # --- the tracker interface the pipeline uses -------------------------------------------
    def seen(self, job: Job) -> bool:
        """Same company + title, or the same posting URL (catches a role retitled on the same page)."""
        cond = jobs_t.c.key == job.key
        if url_key := posting_url(job.url):
            cond = cond | (jobs_t.c.url_key == url_key)
        return self.conn.execute(select(jobs_t.c.key).where(cond).limit(1)).first() is not None

    def add(self, job: Job, status: str, notes: str = "", when: date | None = None,
            at: datetime | None = None) -> None:
        """Record a job the pipeline (or a manual find) has handled. Re-adding a known key logs an event."""
        at = at or now()
        row = {"company": job.company, "title": job.title, "url": job.url, "url_key": posting_url(job.url),
               "source": job.source, "score": job.score, "remote": job.remote, "status": status,
               "notes": notes, "updated_at": at}
        exists = self.conn.execute(select(jobs_t.c.key).where(jobs_t.c.key == job.key)).first()
        if exists:
            self.conn.execute(update(jobs_t).where(jobs_t.c.key == job.key).values(**row))
        else:
            self.conn.execute(insert(jobs_t).values(key=job.key, first_seen=when or at.date(), **row))
        self.conn.execute(insert(events_t).values(job_key=job.key, at=at, status=status, note=notes))
        self._added += 1

    def save(self) -> None:
        self.tx.commit()
        self.tx = self.conn.begin()

    def close(self) -> None:
        if self.tx.is_active:
            self.tx.rollback()
        self.conn.close()
        self.engine.dispose()

    # --- what the CSV can't do -------------------------------------------------------------
    def record_run(self, started_at: datetime, fetched: int, relevant: int, tailored: int,
                   sources: list[str]) -> None:
        self.conn.execute(insert(runs_t).values(started_at=started_at, finished_at=now(), fetched=fetched,
                                                relevant=relevant, tailored=tailored,
                                                sources=",".join(sorted(sources))))

    def resolve(self, ref: str) -> dict:
        """A full key, or a unique prefix of at least 6 characters."""
        if len(ref) < 6:
            raise StatusError("give at least 6 characters of the job key")
        rows = self.conn.execute(select(jobs_t).where(jobs_t.c.key.startswith(ref, autoescape=True))
                                 ).mappings().all()
        if not rows:
            raise StatusError(f"no job with key {ref}")
        if len(rows) > 1:
            raise StatusError(f"{ref} matches {len(rows)} jobs; give more of the key")
        return dict(rows[0])

    def set_status(self, ref: str, status: str, note: str = "", force: bool = False) -> dict:
        """Move a job along its lifecycle, e.g. applied -> interviewing. Illegal jumps need force."""
        if status not in TRANSITIONS:
            raise StatusError(f"unknown status {status!r}; use one of: {', '.join(STATUSES)}")
        job = self.resolve(ref)
        current = job["status"]
        if current == status:
            raise StatusError(f"{job['company']} is already {status}")
        allowed = TRANSITIONS.get(current)
        if allowed is not None and status not in allowed and not force:
            options = ", ".join(sorted(allowed)) or "nothing (final status)"
            raise StatusError(f"{job['company']} is {current}; it can move to {options}. Use --force to override")
        at = now()
        self.conn.execute(update(jobs_t).where(jobs_t.c.key == job["key"]).values(status=status, updated_at=at))
        self.conn.execute(insert(events_t).values(job_key=job["key"], at=at, status=status,
                                                  note=note or (f"forced from {current}" if force else "")))
        self.save()
        return {**job, "status": status, "previous": current}

    def history(self, ref: str) -> list[dict]:
        key = self.resolve(ref)["key"]
        return [dict(r) for r in self.conn.execute(
            select(events_t.c.at, events_t.c.status, events_t.c.note)
            .where(events_t.c.job_key == key).order_by(events_t.c.at, events_t.c.id)).mappings()]

    def counts(self) -> Counter:
        return Counter(dict(self.conn.execute(
            select(jobs_t.c.status, func.count()).group_by(jobs_t.c.status)).all()))

    def runs(self, limit: int = 10) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            select(runs_t).order_by(runs_t.c.started_at.desc()).limit(limit)).mappings()]

    # --- CSV in and out --------------------------------------------------------------------
    def import_csv(self, path: Path) -> dict[str, int]:
        """Load an existing tracker.csv. Each row becomes an event; the last row per key sets the status.

        Keys are taken from the file as written (manual rows may not match Job.key), so nothing is merged
        except rows that share a key. Idempotent: a row already imported (same key, day, status, notes) is skipped.
        """
        with path.open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        missing = set(CSV_FIELDS) - set(rows[0] if rows else CSV_FIELDS)
        if missing:
            raise ValueError(f"{path} is missing columns: {', '.join(sorted(missing))}")
        stats = Counter(rows=len(rows))
        for r in rows:
            day = date.fromisoformat(r["date"])
            at = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
            key = r["key"]
            known = self.conn.execute(select(events_t.c.id).where(
                (events_t.c.job_key == key) & (events_t.c.at == at) & (events_t.c.status == r["status"])
                & (events_t.c.note == r["notes"])).limit(1)).first()
            if known:
                stats["already_imported"] += 1
                continue
            existing = self.conn.execute(select(jobs_t.c.first_seen).where(jobs_t.c.key == key)).first()
            row = {"company": r["company"], "title": r["role"], "url": r["url"], "url_key": posting_url(r["url"]),
                   "source": r["source"], "score": float(r["score"]) if r["score"] else None,
                   "remote": r["remote"] == "yes", "status": r["status"], "notes": r["notes"], "updated_at": at}
            if existing:
                self.conn.execute(update(jobs_t).where(jobs_t.c.key == key).values(**row))
                stats["merged"] += 1
            else:
                self.conn.execute(insert(jobs_t).values(key=key, first_seen=day, **row))
                stats["jobs"] += 1
            self.conn.execute(insert(events_t).values(job_key=key, at=at, status=r["status"], note=r["notes"]))
        self.save()
        return dict(stats)

    def export_csv(self, path: Path) -> int:
        """One row per job, current status, in first-seen order: the same columns the CSV tracker writes."""
        rows = self.conn.execute(select(jobs_t).order_by(jobs_t.c.first_seen, jobs_t.c.updated_at,
                                                         jobs_t.c.key)).mappings().all()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
            w.writeheader()
            for r in rows:
                w.writerow({"date": r["first_seen"].isoformat(), "key": r["key"], "company": r["company"],
                            "role": r["title"], "url": r["url"], "source": r["source"],
                            "score": "" if r["score"] is None else f"{r['score']:g}",
                            "remote": "yes" if r["remote"] else "no", "status": r["status"], "notes": r["notes"]})
        return len(rows)
