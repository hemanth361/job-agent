"""Database store: every test runs on SQLite, and on Postgres when JOBAGENT_TEST_PG_URL is set (CI does)."""
import csv
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("sqlalchemy")

from jobagent.__main__ import main
from jobagent.models import Job, posting_url
from jobagent.pipeline import Tracker, run
from jobagent.store import STATUSES, TRANSITIONS, StatusError, Store, engine_url, meta

EXAMPLE = Path(__file__).parent.parent / "profile.example.yaml"
NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)
PG = os.environ.get("JOBAGENT_TEST_PG_URL")


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.skipif(
    not PG, reason="set JOBAGENT_TEST_PG_URL to run against Postgres"))])
def db_url(request, tmp_path):
    if request.param == "sqlite":
        return f"sqlite:///{(tmp_path / 'jobs.db').as_posix()}"
    from sqlalchemy import create_engine
    engine = create_engine(engine_url(PG))
    meta.drop_all(engine)  # each test starts from an empty schema
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
    engine.dispose()
    return PG


@pytest.fixture
def store(db_url):
    s = Store(db_url)
    yield s
    s.close()


def job(**kw) -> Job:
    base = dict(source="test", title="Senior SDET", company="Acme", url="https://boards.example.com/acme/jobs/1",
                description="Python, Pytest and Playwright. REST API testing. 5+ years.",
                location="Remote (worldwide)", remote=True, posted_at=NOW - timedelta(days=1))
    return Job(**{**base, **kw})


# ---- posting URLs: what counts as "the same posting" -----------------------------------

@pytest.mark.parametrize("a, b", [
    ("https://bitwarden.com/careers/7886272003/?gh_jid=7886272003",
     "https://bitwarden.com/careers/7886272003?gh_jid=7886272003&utm_source=x"),
    ("https://www.linkedin.com/jobs/view/4496268625/", "https://linkedin.com/jobs/view/4496268625?trk=abc"),
    ("https://jobs.lever.co/acme/abc-123", "https://jobs.lever.co/acme/abc-123?lever-source=LinkedIn"),
])
def test_same_posting_matches_across_tracking_params(a, b):
    assert posting_url(a) == posting_url(b) is not None


@pytest.mark.parametrize("url", [
    "", "naukri.com", "naukri.com (see Naukri application history)", "naukri invite (Gmail)",
    "https://acme.com", "https://acme.com/careers", "https://acme.com/careers/?utm_source=linkedin",
    "mailto:jobs@acme.com", "https://www.linkedin.com/jobs-tracker/?stage=applied",
])
def test_placeholders_and_bare_careers_pages_match_nothing(url):
    """The naukri and jobs-tracker values are real, from the tracker; 40+ rows share "naukri.com (…)"."""
    assert posting_url(url) is None


def test_different_greenhouse_jobs_on_one_page_stay_different():
    assert posting_url("https://acme.com/careers?gh_jid=1") != posting_url("https://acme.com/careers?gh_jid=2")


def test_csv_tracker_treats_a_retitled_posting_as_seen(tmp_path):
    """Real case, 2026-12-16: Bitwarden renamed "Senior Software Engineer - SDET" to "Sr. Software Engineer -
    SDET" on the same page, which changed the key, and the job came back as new."""
    url = "https://bitwarden.com/careers/7886272003/?gh_jid=7886272003"
    t = Tracker(tmp_path / "tracker.csv")
    t.add(job(company="Bitwarden", title="Senior Software Engineer - SDET", url=url), "scored")
    renamed = job(company="Bitwarden", title="Sr. Software Engineer - SDET", url=url)
    assert t.seen(renamed)
    assert not t.seen(job(company="Bitwarden", title="Other role", url="naukri.com"))


# ---- store -----------------------------------------------------------------------------

def test_engine_url():
    assert engine_url("postgresql://u:p@127.0.0.1:5432/j") == "postgresql+psycopg://u:p@127.0.0.1:5432/j"
    assert engine_url("postgres://u@h/j") == "postgresql+psycopg://u@h/j"
    assert engine_url("jobs.db") == "sqlite:///jobs.db"
    assert engine_url("sqlite:///x.db") == "sqlite:///x.db"


def test_seen_add_and_save_persist_across_connections(db_url):
    s = Store(db_url)
    a = job()
    assert not s.seen(a)
    s.add(a, "scored")
    s.save()
    s.close()
    s = Store(db_url)
    assert s.seen(a)
    assert s.seen(job(title="Sr. SDET (renamed)", url=a.url + "?utm_source=x"))  # same posting
    assert not s.seen(job(title="Sr. SDET (renamed)", url="https://boards.example.com/acme/jobs/2"))
    assert s.counts() == {"scored": 1}
    s.close()


def test_unsaved_work_is_rolled_back(db_url):
    s = Store(db_url)
    s.add(job(), "scored")
    s.close()  # no save: a crashed run must not leave half its jobs marked as seen
    s = Store(db_url)
    assert not s.seen(job())
    s.close()


def test_lifecycle_and_history(store):
    a = job()
    store.add(a, "tailored", "by deterministic")
    store.save()
    moved = store.set_status(a.key[:8], "applied", "via company site")
    assert (moved["previous"], moved["status"]) == ("tailored", "applied")
    store.set_status(a.key, "interviewing")
    assert [e["status"] for e in store.history(a.key)] == ["tailored", "applied", "interviewing"]
    assert store.history(a.key)[1]["note"] == "via company site"
    assert store.counts() == {"interviewing": 1}


@pytest.mark.parametrize("current, target", [("scored", "interviewing"), ("rejected", "applied"),
                                             ("applied", "tailored"), ("offer", "applied")])
def test_illegal_jumps_need_force(store, current, target):
    a = job()
    store.add(a, current)
    store.save()
    with pytest.raises(StatusError, match="--force"):
        store.set_status(a.key, target)
    store.set_status(a.key, target, force=True)
    assert store.history(a.key)[-1]["note"] == f"forced from {current}"


def test_status_errors(store):
    a, b = job(), job(company="Beta")
    for j in (a, b):
        store.add(j, "scored")
    store.save()
    with pytest.raises(StatusError, match="unknown status"):
        store.set_status(a.key, "ghosted")
    with pytest.raises(StatusError, match="at least 6"):
        store.set_status(a.key[:3], "applied")
    with pytest.raises(StatusError, match="no job"):
        store.set_status("ffffffffffffffff", "applied")
    with pytest.raises(StatusError, match="already"):
        store.set_status(a.key, "scored")


def test_ambiguous_prefix_is_refused(store, tmp_path):
    rows = [{**ROWS[0], "key": "abcdef0000000001"}, {**ROWS[0], "key": "abcdef0000000002", "company": "Beta"}]
    store.import_csv(write_csv(tmp_path / "t.csv", rows))
    with pytest.raises(StatusError, match="matches 2 jobs"):
        store.set_status("abcdef", "applied")
    assert store.set_status("abcdef0000000002", "applied")["company"] == "Beta"


def test_unknown_legacy_status_can_move_anywhere_known(store):
    a = job()
    store.add(a, "linkedin-handoff")  # a status the old CSV used
    store.save()
    assert store.set_status(a.key, "applied")["previous"] == "linkedin-handoff"


def test_every_transition_target_is_a_known_status():
    assert all(t in STATUSES for targets in TRANSITIONS.values() for t in targets)


# ---- CSV import / export ---------------------------------------------------------------

def write_csv(path, rows):
    fields = ["date", "key", "company", "role", "url", "source", "score", "remote", "status", "notes"]
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    return path


ROWS = [
    {"date": "2026-12-08", "key": "aaaaaaaaaaaaaaa1", "company": "Acme", "role": "SDET", "score": "84",
     "url": "https://jobs.lever.co/acme/1", "source": "Lever", "remote": "yes", "status": "tailored", "notes": ""},
    {"date": "2026-12-09", "key": "bbbbbbbbbbbbbbb2", "company": "Beta", "role": "QA, Lead", "score": "",
     "url": "naukri.com", "source": "Naukri (manual)", "remote": "no", "status": "applied",
     "notes": 'said "remote ok", 60-day notice'},
    {"date": "2026-12-10", "key": "aaaaaaaaaaaaaaa1", "company": "Acme", "role": "SDET", "score": "84",
     "url": "https://jobs.lever.co/acme/1", "source": "Lever", "remote": "yes", "status": "applied",
     "notes": "company site"},
]


def test_import_keeps_history_and_is_idempotent(store, tmp_path):
    path = write_csv(tmp_path / "tracker.csv", ROWS)
    assert store.import_csv(path) == {"rows": 3, "jobs": 2, "merged": 1}
    assert store.import_csv(path) == {"rows": 3, "already_imported": 3}
    assert store.counts() == {"applied": 2}
    hist = store.history("aaaaaaaaaaaaaaa1")
    assert [(e["at"].date().isoformat(), e["status"]) for e in hist] == [("2026-12-08", "tailored"),
                                                                        ("2026-12-10", "applied")]
    assert store.seen(job(company="Acme", title="Renamed", url="https://jobs.lever.co/acme/1?lever-source=x"))


def test_export_round_trips_the_tracker_columns(store, tmp_path):
    store.import_csv(write_csv(tmp_path / "in.csv", ROWS))
    assert store.export_csv(tmp_path / "out.csv") == 2
    with (tmp_path / "out.csv").open(newline="", encoding="utf-8") as f:
        out = list(csv.DictReader(f))
    assert out[0] == {**ROWS[2], "date": "2026-12-08"}  # first seen, latest status
    assert out[1] == ROWS[1]  # commas, quotes and an empty score survive


def test_import_rejects_a_file_without_tracker_columns(store, tmp_path):
    (tmp_path / "x.csv").write_text("name,email\na,b\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing columns"):
        store.import_csv(tmp_path / "x.csv")


# ---- pipeline + CLI on the store -------------------------------------------------------

def test_pipeline_on_store_records_jobs_and_runs(db_url, tmp_path):
    jobs = [job(), job(title="Freelance Writer", company="Other"), job(company="Beta", location="US only",
                                                                       url="https://boards.example.com/beta/9")]
    s = Store(db_url)
    run(EXAMPLE, tmp_path, jobs=jobs, chain=None, repo_ok=lambda u: True, tracker=s)
    run(EXAMPLE, tmp_path, jobs=jobs, chain=None, repo_ok=lambda u: True, tracker=s)  # day two: nothing new
    assert sum(s.counts().values()) == 2
    runs = s.runs()
    assert [(r["fetched"], r["relevant"]) for r in runs] == [(3, 0), (3, 2)]  # newest first
    assert not (tmp_path / "tracker.csv").exists()
    s.close()


def test_cli_status_flow(db_url, tmp_path, capsys):
    path = write_csv(tmp_path / "tracker.csv", ROWS)
    main(["import-csv", str(path), "--db", db_url])
    main(["status", "bbbbbbbbbbbbbbb2", "interviewing", "--note", "round 1 booked", "--db", db_url])
    assert "applied -> interviewing" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="can move to"):
        main(["status", "bbbbbbbb", "tailored", "--db", db_url])
    main(["history", "bbbbbbbb", "--db", db_url])
    assert "round 1 booked" in capsys.readouterr().out
    main(["summary", "--db", db_url])
    out = capsys.readouterr().out
    assert "interviewing" in out and "total              2" in out


def test_cli_without_db_explains(monkeypatch):
    monkeypatch.delenv("JOBAGENT_DB_URL", raising=False)
    with pytest.raises(SystemExit, match="--db"):
        main(["summary"])
