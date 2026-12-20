"""Scheduled worker: run the pipeline once a day at a local time, on the database store.

    python -m jobagent worker --profile profile.yaml --db postgresql://... --at 09:00 --tz Asia/Kolkata
    python -m jobagent worker ... --once     # for cron / Task Scheduler: run if today's slot is due, then exit

Rules, all decided from the run log in the database rather than from the worker's memory:
- A slot is due when no successful run (manual or scheduled) started at or after it. A worker started
  late, or a laptop that slept through 09:00, catches up at once; a manual run after 09:00 counts.
- A failed run is logged with its error and retried after `retry_delay`, up to `retries` times; then
  the worker waits for the next day's slot instead of hammering a broken source.
- Two workers on one database never run together: each run is guarded by a lease row that expires
  on its own if a worker dies mid-run.
"""
from __future__ import annotations

import logging
import os
import socket
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from jobagent.store import Store, now

log = logging.getLogger(__name__)
LEASE = "daily-run"


@dataclass(frozen=True)
class Schedule:
    at: time
    tz: ZoneInfo

    @classmethod
    def parse(cls, at: str, tz: str) -> Schedule:
        hh, mm = at.split(":")
        return cls(time(int(hh), int(mm)), ZoneInfo(tz))

    def _slot_on(self, day) -> datetime:
        # A wall time that doesn't exist (DST gap) is shifted by zoneinfo; that is fine for a daily job.
        return datetime.combine(day, self.at, tzinfo=self.tz)

    def latest_slot(self, t: datetime) -> datetime:
        """The most recent slot at or before t."""
        local = t.astimezone(self.tz)
        slot = self._slot_on(local.date())
        return slot if slot <= local else self._slot_on(local.date() - timedelta(days=1))

    def next_slot(self, t: datetime) -> datetime:
        """The first slot strictly after t."""
        local = t.astimezone(self.tz)
        slot = self._slot_on(local.date())
        return slot if slot > local else self._slot_on(local.date() + timedelta(days=1))

    def due(self, t: datetime, last_ok: datetime | None) -> bool:
        return last_ok is None or last_ok < self.latest_slot(t)


def default_holder() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


class Worker:
    """`task` runs the pipeline against the store and records its own successful run."""

    def __init__(self, store: Store, task: Callable[[], object], schedule: Schedule, holder: str | None = None,
                 clock: Callable[[], datetime] = now, retries: int = 2,
                 retry_delay: timedelta = timedelta(minutes=15), lease_ttl: timedelta = timedelta(hours=2),
                 alert: Callable[[int, str, datetime], None] | None = None):
        self.store, self.task, self.schedule, self.clock = store, task, schedule, clock
        self.holder = holder or default_holder()
        self.retries, self.retry_delay, self.lease_ttl = retries, retry_delay, lease_ttl
        self.alert = alert  # called once when a day's retries run out: (failures, last error, next slot)
        self.failures = 0  # consecutive failures for the current slot
        self.gave_up_on: datetime | None = None
        store.trigger = "worker"

    def tick(self) -> tuple[str, timedelta]:
        """Do whatever is due now. Returns (what happened, how long to wait before the next tick)."""
        t = self.clock()
        slot = self.schedule.latest_slot(t)
        until_next = self.schedule.next_slot(t) - t
        if not self.schedule.due(t, self.store.last_ok_run()):
            self.failures, self.gave_up_on = 0, None
            return "idle", until_next
        if self.gave_up_on == slot:
            return "gave-up", until_next
        if not self.store.acquire_lease(LEASE, self.holder, self.lease_ttl):
            log.info("another worker holds the run lease; checking again in 5 minutes")
            return "locked", min(timedelta(minutes=5), until_next)
        started = self.clock()
        try:
            self.task()
        except Exception as err:  # noqa: BLE001 - a worker must log any failure and keep its schedule
            error = f"{type(err).__name__}: {err}"
            self.store.record_failure(started, error)
            self.failures += 1
            if self.failures > self.retries:
                next_slot = self.schedule.next_slot(t)
                log.error("run failed %d times; giving up until %s", self.failures, next_slot.isoformat())
                self._alert(self.failures, error, next_slot)
                self.gave_up_on, self.failures = slot, 0
                return "failed", until_next
            log.warning("run failed (%s); retry %d/%d in %s", err, self.failures, self.retries, self.retry_delay)
            return "failed", min(self.retry_delay, until_next)
        finally:
            self.store.release_lease(LEASE, self.holder)
        self.failures = 0
        return "ran", self.schedule.next_slot(self.clock()) - self.clock()

    def _alert(self, failures: int, error: str, next_slot: datetime) -> None:
        if self.alert is None:
            return
        try:
            self.alert(failures, error, next_slot)
        except Exception as err:  # noqa: BLE001 - a broken notifier must not stop the schedule
            log.error("could not send the failure alert: %s", err)

    def serve(self, sleep: Callable[[float], None], max_ticks: int | None = None,
              max_sleep: timedelta = timedelta(hours=1)) -> None:
        """Tick forever. Sleeps are capped at an hour so a clock change or a suspended laptop is noticed."""
        ticks = 0
        while max_ticks is None or ticks < max_ticks:
            outcome, wait = self.tick()
            ticks += 1
            wait = max(timedelta(seconds=1), min(wait, max_sleep))
            log.info("%s; next check in %s", outcome, str(wait).split(".")[0])
            sleep(wait.total_seconds())
