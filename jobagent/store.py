"""The tracker in a database: SQLite for one machine, Postgres for the scheduled worker and dashboard.

Same three calls as the CSV tracker (seen / add / save) so the pipeline doesn't care which one it has,
plus what a CSV can't do well: a status history per job, a log of every run, and status changes
that follow the real application lifecycle.
"""
from __future__ import annotations

import csv
import logging
from collections import Counter
from datetime import date, datetime, timedelta, timezone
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
    inspect,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError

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
    Column("status", String(16), nullable=False, default="ok"),  # ok | failed
    Column("trigger", String(16), nullable=False, default="manual"),  # manual | worker
    Column("error", Text, nullable=False, default=""),
)
leases_t = Table(
    "leases", meta,
    Column("name", String(64), primary_key=True),
    Column("holder", String(200), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
)
MIGRATIONS = Path(__file__).parent / "migrations"
FIRST_REVISION = "0001"  # the schema databases had before migrations existed
log = logging.getLogger(__name__)


class StatusError(ValueError):
    pass


class JobNotFound(StatusError):
    pass


class TransitionError(StatusError):
    """The job exists, but the lifecycle doesn't allow this move (or it is already there)."""


# A job has reached a stage if it ever had that status or a later one, so the funnel never widens.
# Rejected and withdrawn are only reachable after applying, so they count as applied: a CSV import keeps
# just each job's latest status, and without this its rejections would never have been applied for.
LADDER = ("tailored", "applied", "interviewing", "offer")
AFTER_APPLYING = ("rejected", "withdrawn")
ANSWERS = ("interviewing", "offer", "rejected")
SORTS = {"score": jobs_t.c.score, "updated": jobs_t.c.updated_at, "first_seen": jobs_t.c.first_seen,
         "company": func.lower(jobs_t.c.company)}


def engine_url(url: str) -> str:
    """postgresql://… -> psycopg 3 driver; a bare file path -> SQLite."""
    if url.startswith(("postgresql://", "postgres://")):
        return "postgresql+psycopg://" + url.split("://", 1)[1]
    if "://" not in url:
        return f"sqlite:///{Path(url).as_posix()}"
    return url


def now() -> datetime:
    return datetime.now(timezone.utc)


def utc(dt: datetime) -> datetime:
    """SQLite hands back naive datetimes; everything is stored in UTC."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def alembic_config(conn):
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", MIGRATIONS.as_posix())
    cfg.attributes["connection"] = conn
    return cfg


def migrate(engine, revision: str = "head") -> str | None:
    """Upgrade the schema to `revision` with Alembic and return the revision it is at.

    A database made before migrations existed (tables but no alembic_version) is stamped at 0001 first,
    so trackers from 2026-12-17 upgrade in place instead of needing export, recreate, import.
    """
    from alembic import command
    from alembic.runtime.migration import MigrationContext

    with engine.begin() as conn:
        cfg = alembic_config(conn)
        tables = set(inspect(conn).get_table_names())
        if "jobs" in tables and "alembic_version" not in tables:
            log.info("database predates migrations: stamping %s", FIRST_REVISION)
            command.stamp(cfg, FIRST_REVISION)
        command.upgrade(cfg, revision)
        return MigrationContext.configure(conn).get_current_revision()


class Store:
    def __init__(self, url: str | None = None, *, engine=None):
        """Open a URL (migrating it), or borrow an engine someone already migrated (the API, per request)."""
        self._owns_engine = engine is None
        if engine is None:
            engine = create_engine(engine_url(url), future=True)
            migrate(engine)
        self.engine = engine
        self.trigger = "manual"  # the worker sets "worker" so the run log says who started each run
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
        if self._owns_engine:
            self.engine.dispose()

    # --- what the CSV can't do -------------------------------------------------------------
    def record_run(self, started_at: datetime, fetched: int, relevant: int, tailored: int,
                   sources: list[str], status: str = "ok", error: str = "") -> None:
        self.conn.execute(insert(runs_t).values(started_at=started_at, finished_at=now(), fetched=fetched,
                                                relevant=relevant, tailored=tailored,
                                                sources=",".join(sorted(sources)), status=status,
                                                trigger=self.trigger, error=error[:2000]))

    def record_failure(self, started_at: datetime, error: str) -> None:
        """Drop a failed run's half-written jobs (the retry reconsiders them) but keep the failure."""
        self.tx.rollback()
        self.tx = self.conn.begin()
        self.record_run(started_at, 0, 0, 0, [], status="failed", error=error)
        self.save()

    def last_ok_run(self) -> datetime | None:
        """Start time of the latest successful run, manual or scheduled."""
        at = self.conn.execute(select(func.max(runs_t.c.started_at)).where(runs_t.c.status == "ok")).scalar()
        return utc(at) if at else None

    # --- one worker at a time ----------------------------------------------------------------
    def acquire_lease(self, name: str, holder: str, ttl: timedelta) -> bool:
        """Take (or renew) a named lease. False while another holder's lease is unexpired.

        A table row rather than a Postgres advisory lock: it works the same on SQLite,
        and a crashed worker's lease simply expires.
        """
        self.save()  # never lose pending work to the rollback below
        t = now()
        taken = self.conn.execute(update(leases_t).where(
            (leases_t.c.name == name) & ((leases_t.c.expires_at < t) | (leases_t.c.holder == holder))
        ).values(holder=holder, expires_at=t + ttl)).rowcount
        if not taken:
            try:
                self.conn.execute(insert(leases_t).values(name=name, holder=holder, expires_at=t + ttl))
            except IntegrityError:  # the row exists and someone else holds it
                self.tx.rollback()
                self.tx = self.conn.begin()
                return False
        self.save()
        return True

    def release_lease(self, name: str, holder: str) -> None:
        self.conn.execute(leases_t.delete().where((leases_t.c.name == name) & (leases_t.c.holder == holder)))
        self.save()

    def resolve(self, ref: str) -> dict:
        """A full key, or a unique prefix of at least 6 characters."""
        if len(ref) < 6:
            raise StatusError("give at least 6 characters of the job key")
        rows = self.conn.execute(select(jobs_t).where(jobs_t.c.key.startswith(ref, autoescape=True))
                                 ).mappings().all()
        if not rows:
            raise JobNotFound(f"no job with key {ref}")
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
            raise TransitionError(f"{job['company']} is already {status}")
        allowed = TRANSITIONS.get(current)
        if allowed is not None and status not in allowed and not force:
            options = ", ".join(sorted(allowed)) or "nothing (final status)"
            raise TransitionError(f"{job['company']} is {current}; it can move to {options}. Use --force to override")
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

    # --- what the dashboard reads ------------------------------------------------------------
    def list_jobs(self, statuses: list[str] | None = None, q: str = "", min_score: float | None = None,
                  remote: bool | None = None, sort: str = "score", descending: bool = True,
                  limit: int = 50, offset: int = 0) -> tuple[int, list[dict]]:
        """One page of jobs and how many match in all. Unscored jobs sort last either way; key breaks ties."""
        if sort not in SORTS:
            raise ValueError(f"sort by one of: {', '.join(SORTS)}")
        cond = []
        if statuses:
            cond.append(jobs_t.c.status.in_(statuses))
        if q := q.strip().lower():
            cond.append(func.lower(jobs_t.c.company).contains(q, autoescape=True)
                        | func.lower(jobs_t.c.title).contains(q, autoescape=True))
        if min_score is not None:
            cond.append(jobs_t.c.score >= min_score)
        if remote is not None:
            cond.append(jobs_t.c.remote == remote)
        total = self.conn.execute(select(func.count()).select_from(jobs_t).where(*cond)).scalar_one()
        col = SORTS[sort]
        order = (col.desc() if descending else col.asc()).nulls_last()
        rows = self.conn.execute(select(jobs_t).where(*cond).order_by(order, jobs_t.c.key)
                                 .limit(limit).offset(offset)).mappings().all()
        return total, [dict(r) for r in rows]

    def funnel(self) -> list[dict]:
        """Jobs tracked, then jobs that reached each LADDER stage (ever, so a later rejection still counts)."""
        out = [{"stage": "tracked", "jobs": self.conn.execute(select(func.count()).select_from(jobs_t)).scalar_one()}]
        for i, stage in enumerate(LADDER):
            reached = LADDER[i:] + (AFTER_APPLYING if i <= LADDER.index("applied") else ())
            n = self.conn.execute(select(func.count(func.distinct(events_t.c.job_key)))
                                  .where(events_t.c.status.in_(reached))).scalar_one()
            out.append({"stage": stage, "jobs": n})
        return out

    def answered(self) -> int:
        """Applied jobs that got any answer: an interview, an offer or a rejection (all imply applying)."""
        return self.conn.execute(select(func.count(func.distinct(events_t.c.job_key)))
                                 .where(events_t.c.status.in_(ANSWERS))).scalar_one()

    def activity(self, since: datetime, tz: str = "UTC") -> dict[date, Counter]:
        """Per local day since `since`: jobs first seen ("new") and each status set that day."""
        from zoneinfo import ZoneInfo
        zone = ZoneInfo(tz)
        days: dict[date, Counter] = {}
        for at, status in self.conn.execute(select(events_t.c.at, events_t.c.status).where(events_t.c.at >= since)):
            days.setdefault(utc(at).astimezone(zone).date(), Counter())[status] += 1
        for (first,) in self.conn.execute(select(jobs_t.c.first_seen).where(jobs_t.c.first_seen >= since.date())):
            days.setdefault(first, Counter())["new"] += 1
        return days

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
