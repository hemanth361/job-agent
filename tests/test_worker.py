"""Migrations, the run lease, the daily schedule and the worker.

SQLite always; Postgres too when JOBAGENT_TEST_PG_URL is set.
"""
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("alembic")

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text
from test_store import db_url, job  # noqa: F401 - db_url is a fixture

from jobagent.__main__ import main
from jobagent.store import Store, alembic_config, engine_url, meta, migrate
from jobagent.worker import LEASE, Schedule, Worker

EXAMPLE = Path(__file__).parent.parent / "profile.example.yaml"
IST = ZoneInfo("Asia/Kolkata")
NINE = Schedule(time(9, 0), IST)


def ist(*args) -> datetime:
    return datetime(*args, tzinfo=IST).astimezone(timezone.utc)


# ---- migrations ------------------------------------------------------------------------

def test_migrations_build_exactly_the_schema_the_code_uses(db_url):  # noqa: F811
    engine = create_engine(engine_url(db_url))
    assert migrate(engine) == "0002"
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), meta)
    engine.dispose()
    assert diff == []  # a column added to store.py without a migration fails here


def test_database_from_before_migrations_is_stamped_and_upgraded(db_url):  # noqa: F811
    """Trackers made by the 2026-12-17 release have tables but no alembic_version."""
    engine = create_engine(engine_url(db_url))
    with engine.begin() as conn:
        command.upgrade(alembic_config(conn), "0001")
        conn.execute(text("DROP TABLE alembic_version"))
        conn.execute(text("INSERT INTO runs (started_at, finished_at, fetched, relevant, tailored, sources) "
                          "VALUES (:t, :t, 210, 81, 13, 'remoteok')"), {"t": datetime(2026, 12, 17, 3, 30)})
    engine.dispose()
    s = Store(db_url)
    [old] = s.runs()
    assert (old["fetched"], old["status"], old["trigger"], old["error"]) == (210, "ok", "manual", "")
    assert s.last_ok_run() == datetime(2026, 12, 17, 3, 30, tzinfo=timezone.utc)
    s.close()


def test_downgrade_and_upgrade_round_trip_keeps_jobs(db_url):  # noqa: F811
    s = Store(db_url)
    s.add(job(), "scored")
    s.save()
    s.close()
    engine = create_engine(engine_url(db_url))
    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0001")
        assert "leases" not in inspect(conn).get_table_names()
        assert "status" not in {c["name"] for c in inspect(conn).get_columns("runs")}
    engine.dispose()
    s = Store(db_url)  # upgrades again
    assert s.counts() == {"scored": 1}
    s.close()


# ---- lease -----------------------------------------------------------------------------

def test_lease_is_exclusive_until_released_or_expired(db_url):  # noqa: F811
    a, b = Store(db_url), Store(db_url)  # two workers, two connections
    hour = timedelta(hours=1)
    assert a.acquire_lease(LEASE, "a", hour)
    assert not b.acquire_lease(LEASE, "b", hour)
    assert a.acquire_lease(LEASE, "a", hour)  # renewing your own lease is fine
    a.release_lease(LEASE, "a")
    assert b.acquire_lease(LEASE, "b", timedelta(seconds=-1))  # b takes it, but it is already expired
    assert a.acquire_lease(LEASE, "a", hour)  # so a crashed holder never blocks the next worker
    b.release_lease(LEASE, "b")  # not b's any more: a no-op
    assert not b.acquire_lease(LEASE, "b", hour)
    a.close()
    b.close()


# ---- schedule --------------------------------------------------------------------------

@pytest.mark.parametrize("t, latest, nxt", [
    (ist(2026, 12, 18, 8, 59), ist(2026, 12, 17, 9), ist(2026, 12, 18, 9)),
    (ist(2026, 12, 18, 9, 0), ist(2026, 12, 18, 9), ist(2026, 12, 19, 9)),
    (ist(2026, 12, 18, 23, 30), ist(2026, 12, 18, 9), ist(2026, 12, 19, 9)),
    (datetime(2026, 12, 18, 2, 0, tzinfo=timezone.utc), ist(2026, 12, 17, 9), ist(2026, 12, 18, 9)),  # 07:30 IST
])
def test_slots_are_in_local_time(t, latest, nxt):
    assert NINE.latest_slot(t) == latest
    assert NINE.next_slot(t) == nxt


def test_slots_follow_daylight_saving():
    ny = Schedule.parse("09:00", "America/New_York")
    before = datetime(2027, 3, 13, 15, tzinfo=timezone.utc)  # 10:00 EST, the day before clocks go forward
    assert ny.next_slot(before) == datetime(2027, 3, 14, 13, tzinfo=timezone.utc)  # 09:00 EDT = 13:00 UTC


@pytest.mark.parametrize("last_ok, due", [
    (None, True),  # never ran
    (ist(2026, 12, 17, 9, 0), True),  # yesterday's run
    (ist(2026, 12, 18, 8, 0), True),  # a manual run before today's slot doesn't count
    (ist(2026, 12, 18, 9, 0), False),
    (ist(2026, 12, 18, 10, 0), False),  # a manual run after the slot does
])
def test_due_means_no_successful_run_since_the_slot(last_ok, due):
    assert NINE.due(ist(2026, 12, 18, 11, 0), last_ok) is due


# ---- worker ----------------------------------------------------------------------------

class Clock:
    def __init__(self, t: datetime):
        self.t = t

    def __call__(self) -> datetime:
        return self.t


def recording_task(store, clock, fail_times=0):
    calls = []

    def task():
        calls.append(clock())
        store.add(job(company=f"Co{len(calls)}", url=f"https://boards.example.com/x/{len(calls)}"), "scored")
        if len(calls) <= fail_times:
            raise ConnectionError("job board down")
        store.record_run(clock(), fetched=3, relevant=1, tailored=0, sources=["test"])
        store.save()
    return task, calls


def test_worker_catches_up_then_waits_for_the_next_slot(db_url):  # noqa: F811
    s = Store(db_url)
    clock = Clock(ist(2026, 12, 18, 14, 0))  # started long after 09:00, nothing ran today
    task, calls = recording_task(s, clock)
    w = Worker(s, task, NINE, holder="w1", clock=clock)
    assert w.tick() == ("ran", timedelta(hours=19))
    clock.t += timedelta(minutes=1)
    assert w.tick() == ("idle", timedelta(hours=18, minutes=59))
    clock.t = ist(2026, 12, 19, 9, 0)
    assert w.tick()[0] == "ran"
    assert len(calls) == 2
    assert [r["trigger"] for r in s.runs()] == ["worker", "worker"]
    s.close()


def test_worker_retries_then_gives_up_until_tomorrow(db_url):  # noqa: F811
    s = Store(db_url)
    clock = Clock(ist(2026, 12, 18, 9, 0))
    task, calls = recording_task(s, clock, fail_times=10)
    w = Worker(s, task, NINE, holder="w1", clock=clock, retries=2, retry_delay=timedelta(minutes=15))
    for _ in range(2):
        assert w.tick() == ("failed", timedelta(minutes=15))
        clock.t += timedelta(minutes=15)
    assert w.tick() == ("failed", timedelta(hours=23, minutes=30))  # third failure: stop for today
    clock.t += timedelta(minutes=15)
    assert w.tick()[0] == "gave-up"
    assert len(calls) == 3
    runs = s.runs()
    assert [r["status"] for r in runs] == ["failed"] * 3
    assert runs[0]["error"] == "ConnectionError: job board down"
    assert s.counts() == {}  # half-written jobs of failed runs are rolled back
    clock.t = ist(2026, 12, 19, 9, 0)  # a new day gets fresh retries
    assert w.tick() == ("failed", timedelta(minutes=15))
    s.close()


def test_failed_run_then_success_on_retry(db_url):  # noqa: F811
    s = Store(db_url)
    clock = Clock(ist(2026, 12, 18, 9, 0))
    task, calls = recording_task(s, clock, fail_times=1)
    w = Worker(s, task, NINE, holder="w1", clock=clock)
    assert w.tick()[0] == "failed"
    clock.t += timedelta(minutes=15)
    assert w.tick()[0] == "ran"
    assert [r["status"] for r in s.runs()] == ["ok", "failed"]
    assert s.counts() == {"scored": 1}  # only the successful attempt's job is kept
    assert s.acquire_lease(LEASE, "someone-else", timedelta(minutes=1))  # lease released after each run
    s.close()


def test_second_worker_waits_while_the_first_holds_the_lease(db_url):  # noqa: F811
    first, second = Store(db_url), Store(db_url)
    clock = Clock(ist(2026, 12, 18, 9, 0))
    assert first.acquire_lease(LEASE, "w1", timedelta(hours=2))  # w1 is mid-run
    task, calls = recording_task(second, clock)
    assert Worker(second, task, NINE, holder="w2", clock=clock).tick() == ("locked", timedelta(minutes=5))
    assert calls == []
    first.close()
    second.close()


def test_serve_caps_each_sleep_at_an_hour(db_url):  # noqa: F811
    s = Store(db_url)
    clock = Clock(ist(2026, 12, 18, 9, 0))
    task, _ = recording_task(s, clock)
    slept = []
    Worker(s, task, NINE, holder="w1", clock=clock).serve(slept.append, max_ticks=3)
    assert slept == [3600.0] * 3  # ran, then idle with 24 h to go: never one long sleep
    s.close()


def test_cli_worker_once_runs_then_is_idle(db_url, tmp_path, capsys):  # noqa: F811
    args = ["worker", "--profile", str(EXAMPLE), "--out", str(tmp_path), "--db", db_url, "--once", "--no-llm",
            "--at", "00:00", "--tz", "UTC"]
    main(args)  # network is blocked in tests, so every source fails soft and the run finds nothing
    assert capsys.readouterr().out.startswith("ran;")
    main(args)
    assert capsys.readouterr().out.startswith("idle;")
    main(["summary", "--db", db_url])
    assert "(worker): fetched 0" in capsys.readouterr().out


def test_cli_worker_needs_a_database(monkeypatch):
    monkeypatch.delenv("JOBAGENT_DB_URL", raising=False)
    with pytest.raises(SystemExit, match="schedule in the database"):
        main(["worker", "--profile", str(EXAMPLE), "--once"])


def test_alert_is_sent_once_when_a_days_retries_run_out(db_url):  # noqa: F811
    s = Store(db_url)
    clock = Clock(ist(2026, 12, 18, 9, 0))
    task, _ = recording_task(s, clock, fail_times=10)
    alerts = []
    w = Worker(s, task, NINE, holder="w1", clock=clock, retries=1, alert=lambda *a: alerts.append(a))
    w.tick()
    assert alerts == []  # a retry is still coming
    clock.t += timedelta(minutes=15)
    w.tick()
    clock.t += timedelta(minutes=15)
    assert w.tick()[0] == "gave-up"
    assert alerts == [(2, "ConnectionError: job board down", datetime(2026, 12, 19, 9, 0, tzinfo=IST))]
    s.close()


def test_broken_alert_does_not_stop_the_worker(db_url):  # noqa: F811
    s = Store(db_url)
    clock = Clock(ist(2026, 12, 18, 9, 0))
    task, _ = recording_task(s, clock, fail_times=10)

    def broken(*_):
        raise RuntimeError("telegram down")
    w = Worker(s, task, NINE, holder="w1", clock=clock, retries=0, alert=broken)
    assert w.tick() == ("failed", timedelta(hours=24))
    assert w.tick()[0] == "gave-up"
    s.close()


def test_cli_worker_telegram_failure_does_not_fail_the_run(db_url, tmp_path, monkeypatch, capsys):  # noqa: F811
    from jobagent.telegram import Telegram, TelegramError

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "1:test")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")

    def down(self, text):
        raise TelegramError("HTTP 400: Bad Request: chat not found")
    monkeypatch.setattr(Telegram, "send", down)
    main(["worker", "--profile", str(EXAMPLE), "--out", str(tmp_path), "--db", db_url, "--once", "--no-llm",
          "--at", "00:00", "--tz", "UTC", "--telegram"])
    assert capsys.readouterr().out.startswith("ran;")  # a re-run would find nothing new, so don't retry
    assert [r["status"] for r in Store(db_url).runs()] == ["ok"]
