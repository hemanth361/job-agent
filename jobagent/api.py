"""Read/write JSON API over the store: the backend the web dashboard talks to.

    python -m jobagent serve --db jobs.db            # http://127.0.0.1:8000/docs

Everything a person does from the dashboard goes through the same Store calls as the CLI, so the lifecycle
rules (scored -> tailored -> applied -> interviewing -> offer, illegal jumps need force) hold in both.

It binds to 127.0.0.1. Set JOBAGENT_API_TOKEN to require `Authorization: Bearer <token>` on every route
but /api/health; `serve` refuses any other host without one, because the tracker is personal data.

With the dashboard built (`cd web && npm ci && npm run build`), `serve` also serves it at / from web/dist, same
origin as the API, so the browser needs no CORS and the token never leaves this host.
"""

import hmac
import os
from collections.abc import Iterator
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import create_engine

from jobagent.store import (
    SORTS,
    STATUSES,
    TRANSITIONS,
    JobNotFound,
    StatusError,
    Store,
    TransitionError,
    engine_url,
    migrate,
    now,
    utc,
)

DEFAULT_ORIGINS = ("http://127.0.0.1:3000", "http://localhost:3000")  # the dashboard's Vite dev server
WEB_DIST = Path(__file__).resolve().parent.parent / "web" / "dist"  # a source checkout's built dashboard
# The built dashboard loads only its own scripts and styles and talks only to this origin.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
TOKEN_ENV = "JOBAGENT_API_TOKEN"
LOOPBACK = {"127.0.0.1", "::1", "localhost"}


class JobOut(BaseModel):
    key: str
    company: str
    title: str
    url: str
    source: str
    score: float | None
    remote: bool
    status: str
    notes: str
    first_seen: date
    updated_at: datetime


class EventOut(BaseModel):
    at: datetime
    status: str
    note: str


class JobDetail(JobOut):
    history: list[EventOut]
    next: list[str] = Field(description="statuses this job may move to without force")


class JobPage(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[JobOut]


class StatusChange(BaseModel):
    status: str
    note: str = Field("", max_length=2000)
    force: bool = False


class Stage(BaseModel):
    stage: str
    jobs: int


class RunOut(BaseModel):
    id: int
    started_at: datetime
    finished_at: datetime
    fetched: int
    relevant: int
    tailored: int
    sources: list[str]
    status: str
    trigger: str
    error: str


class Summary(BaseModel):
    total: int
    by_status: dict[str, int]
    funnel: list[Stage]
    response_rate: float | None = Field(description="applied jobs that got any answer (interview, offer, rejection)")
    last_run: RunOut | None
    last_ok_run: datetime | None


class Day(BaseModel):
    day: date
    new: int
    applied: int
    interviewing: int
    rejected: int


def next_statuses(status: str) -> list[str]:
    """A legacy status (not in the lifecycle) may move to any known one, like set_status allows."""
    allowed = TRANSITIONS.get(status)
    return sorted(allowed if allowed is not None else set(STATUSES) - {status})


def _job(row: dict) -> dict:
    return {**row, "updated_at": utc(row["updated_at"])}


def _run(row: dict) -> RunOut:
    return RunOut(**{**row, "started_at": utc(row["started_at"]), "finished_at": utc(row["finished_at"]),
                     "sources": [s for s in row["sources"].split(",") if s]})


def make_engine(url: str):
    full = engine_url(url)
    # FastAPI may set up and tear down a request on different threadpool threads; each request has its own
    # connection, so SQLite's same-thread check only gets in the way. timeout waits out the worker's writes.
    args = {"check_same_thread": False, "timeout": 15} if full.startswith("sqlite") else {}
    return create_engine(full, future=True, connect_args=args)


def create_app(db_url: str, token: str | None = None, origins: tuple[str, ...] = DEFAULT_ORIGINS,
               web_dir: Path | None = None) -> FastAPI:
    engine = make_engine(db_url)
    migrate(engine)

    @asynccontextmanager
    async def lifespan(_app):
        yield
        engine.dispose()

    app = FastAPI(title="jobagent", version="0.1.0", lifespan=lifespan,
                  description="Jobs, their status history and run log from the jobagent tracker.")
    app.add_middleware(CORSMiddleware, allow_origins=list(origins), allow_methods=["GET", "POST"],
                       allow_headers=["Authorization", "Content-Type"])

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if not request.url.path.startswith(("/api/", "/docs", "/redoc", "/openapi.json")):
            response.headers.setdefault("Content-Security-Policy", CSP)  # /docs loads Swagger UI from a CDN
        return response

    def authorized(request: Request) -> None:
        if not token:
            return
        scheme, _, given = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(given.encode(), token.encode()):
            raise HTTPException(401, "missing or wrong bearer token", headers={"WWW-Authenticate": "Bearer"})

    def store() -> Iterator[Store]:
        s = Store(engine=engine)
        try:
            yield s
        finally:
            s.close()

    Db = Annotated[Store, Depends(store)]
    guarded = [Depends(authorized)]

    def lookup(db: Store, ref: str) -> dict:
        try:
            return db.resolve(ref)
        except JobNotFound as err:
            raise HTTPException(404, str(err)) from None
        except StatusError as err:  # too short or ambiguous
            raise HTTPException(400, str(err)) from None

    @app.get("/api/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/api/statuses", dependencies=guarded)
    def statuses() -> dict[str, list[str]]:
        """The lifecycle: each status and where it may go next."""
        return {s: sorted(t) for s, t in TRANSITIONS.items()}

    @app.get("/api/jobs", dependencies=guarded)
    def jobs(db: Db,
             status: Annotated[list[str] | None, Query(description="repeat to match any of several")] = None,
             q: Annotated[str, Query(max_length=200, description="company or title contains")] = "",
             min_score: Annotated[float | None, Query(ge=0, le=100)] = None,
             remote: bool | None = None,
             sort: Annotated[str, Query(pattern="^(" + "|".join(SORTS) + ")$")] = "score",
             order: Annotated[str, Query(pattern="^(asc|desc)$")] = "desc",
             limit: Annotated[int, Query(ge=1, le=200)] = 50,
             offset: Annotated[int, Query(ge=0)] = 0) -> JobPage:
        total, rows = db.list_jobs(status, q, min_score, remote, sort, order == "desc", limit, offset)
        return JobPage(total=total, limit=limit, offset=offset, items=[JobOut(**_job(r)) for r in rows])

    @app.get("/api/jobs/{ref}", dependencies=guarded)
    def job(db: Db, ref: str) -> JobDetail:
        row = lookup(db, ref)
        history = [EventOut(at=utc(e["at"]), status=e["status"], note=e["note"]) for e in db.history(row["key"])]
        return JobDetail(**_job(row), history=history, next=next_statuses(row["status"]))

    @app.post("/api/jobs/{ref}/status", dependencies=guarded)
    def set_status(db: Db, ref: str, change: StatusChange) -> JobDetail:
        """Move a job along its lifecycle. 409 for a move it doesn't allow unless force is true."""
        key = lookup(db, ref)["key"]
        try:
            db.set_status(key, change.status, change.note, change.force)
        except TransitionError as err:
            raise HTTPException(409, str(err).replace("Use --force", "Send force: true")) from None
        except StatusError as err:  # unknown status
            raise HTTPException(422, str(err)) from None
        return job(db, key)

    @app.get("/api/summary", dependencies=guarded)
    def summary(db: Db) -> Summary:
        counts = db.counts()
        funnel = db.funnel()
        applied = next(f["jobs"] for f in funnel if f["stage"] == "applied")
        runs = db.runs(1)
        return Summary(total=sum(counts.values()), by_status=dict(counts.most_common()),
                       funnel=[Stage(**f) for f in funnel],
                       response_rate=round(db.answered() / applied, 3) if applied else None,
                       last_run=_run(runs[0]) if runs else None, last_ok_run=db.last_ok_run())

    @app.get("/api/activity", dependencies=guarded)
    def activity(db: Db, days: Annotated[int, Query(ge=1, le=365)] = 30,
                 tz: Annotated[str, Query(max_length=64)] = "Asia/Kolkata") -> list[Day]:
        """One row per local day, oldest first, zeros included, for the dashboard's activity chart."""
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            today = now().astimezone(ZoneInfo(tz)).date()
        except (ZoneInfoNotFoundError, ValueError):
            raise HTTPException(422, f"unknown time zone {tz!r}") from None
        first = today - timedelta(days=days - 1)
        since = datetime.combine(first, datetime.min.time(), ZoneInfo(tz))
        seen = db.activity(since, tz)
        out = []
        for i in range(days):
            day = first + timedelta(days=i)
            c = seen.get(day, {})
            out.append(Day(day=day, new=c.get("new", 0), applied=c.get("applied", 0),
                           interviewing=c.get("interviewing", 0), rejected=c.get("rejected", 0)))
        return out

    @app.get("/api/runs", dependencies=guarded)
    def runs(db: Db, limit: Annotated[int, Query(ge=1, le=100)] = 20) -> list[RunOut]:
        return [_run(r) for r in db.runs(limit)]

    if web_dir is not None:
        if not (web_dir / "index.html").is_file():
            raise FileNotFoundError(f"no built dashboard in {web_dir}: run `npm ci && npm run build` in web/")
        import mimetypes

        from fastapi.staticfiles import StaticFiles

        # Python reads these from the Windows registry, where .js can be text/plain; with nosniff a browser
        # then refuses to run the dashboard's module script. Pin the ones the build emits.
        for ext, kind in ((".js", "text/javascript"), (".css", "text/css"), (".svg", "image/svg+xml")):
            mimetypes.add_type(kind, ext)

        # Mounted last, so every /api route above wins. The page itself holds no data: it needs the token
        # (when one is set) for every call it makes.
        app.mount("/", StaticFiles(directory=web_dir, html=True), name="dashboard")

    return app


def check_bind(host: str, token: str | None) -> None:
    if host not in LOOPBACK and not token:
        raise SystemExit(f"refusing to serve the tracker on {host} without {TOKEN_ENV} set")


def serve(db_url: str, host: str = "127.0.0.1", port: int = 8000, origins: tuple[str, ...] = DEFAULT_ORIGINS,
          web_dir: Path | None = None):
    import uvicorn

    token = os.environ.get(TOKEN_ENV) or None
    check_bind(host, token)
    uvicorn.run(create_app(db_url, token, origins, web_dir), host=host, port=port)

